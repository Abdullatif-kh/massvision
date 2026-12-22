// The try-out page: one item in the bowl at a time, the way the real scale works through it.
//
// Taken from the real scale: the photos, the weights, the way the weight settles, and the INT8 model that names the item (app/js/model.js).
// Simulated: the scale itself, the internet connection and the shop on the receipt.
import { loadModel, modelView } from "../app/js/model.js";
import { makeScreen, ready } from "../app/js/screen.js";
import { zatcaCode, qrSvg } from "../app/js/zatca.js";

const AR = document.documentElement.lang === "ar", t = (en, ar) => AR ? ar : en;
const app = new URL("../app/", import.meta.url).href, $ = id => document.getElementById(id), sleep = ms => new Promise(r => setTimeout(r, ms));
const NAMES = {
  tomatoes: t("Tomatoes", "طماطم"), oranges: t("Oranges", "برتقال"), bananas: t("Bananas", "موز"), cucumbers: t("Cucumbers", "خيار"), apple: t("An apple", "تفاحة"), mouse: t("A mouse", "فأرة كمبيوتر"), phone: t("A phone", "جوال"),
  tomato: t("Tomato", "طماطم"), orange: t("Orange", "برتقال"), banana: t("Banana", "موز"), cucumber: t("Cucumber", "خيار"),
};
const label = id => id === "apple" ? t("Apple", "تفاح") : NAMES[id];
const SHOP = { name: t("Green Corner", "الركن الأخضر"), vat_number: "300000000000003" };
const VIEW = [320, 240, 480];                                       // the part of the photo that the model sees
const REST = { wifi: true, camera: true, tries: 0 };

let data, model, show, online = true, waiting = 0, number = 1001, turn = 0, last = { mode: "place", grams: 0 };
const screen = s => { last = s; show({ ...REST, wifi: online, server: online, ...s }); };
const say = (text, more = "", look = "") => { $("say").textContent = text; $("more").textContent = more; $("say").parentNode.className = "answer " + look; };
const kilos = grams => (grams / 1000).toFixed(3);
const sales = n => AR ? (n === 1 ? "عملية بيع واحدة" : n === 2 ? "عمليتا بيع" : n <= 10 ? `${n} عمليات بيع` : `${n} عملية بيع`) : n === 1 ? "1 sale" : `${n} sales`;

function internet(text) {
  $("net").setAttribute("aria-checked", online);
  $("netSays").textContent = text ?? (online ? t("On", "متصل") : waiting ? t(`Off. ${sales(waiting)} kept`, `مفصول. حُفظت ${sales(waiting)}`) : t("Off, still selling", "مفصول والبيع مستمر"));
}
$("net").onclick = () => {
  online = !online;
  const arrived = online ? waiting : 0;
  if (online) waiting = 0;
  internet(arrived ? t(`On. ${sales(arrived)} sent`, `متصل. أُرسلت ${sales(arrived)}`) : undefined);
  if (show) screen(last);
};

async function pixels(url) {
  const image = new Image();
  image.src = url;
  await image.decode();
  const c = Object.assign(document.createElement("canvas"), { width: 640, height: 480 }), pen = c.getContext("2d", { willReadFrequently: true });
  const k = Math.max(640 / image.width, 480 / image.height), w = image.width * k, h = image.height * k;
  pen.drawImage(image, (640 - w) / 2, (480 - h) / 2, w, h);
  return pen.getImageData(0, 0, 640, 480);
}

async function put(item, button) {
  const mine = ++turn, gone = () => mine !== turn;
  document.querySelectorAll("#items button").forEach(b => b.setAttribute("aria-pressed", b === button));
  if (innerWidth < 900) document.querySelector(".machine").scrollIntoView({ behavior: "smooth", block: "start" });
  $("paper").replaceChildren();
  $("bowl").className = "bowl";
  const frame = await pixels(item.url);
  if (gone()) return;
  $("photo").src = item.url; $("photo").alt = item.name;
  void $("bowl").offsetWidth;
  $("bowl").classList.add("dropped");

  // The weight swings in exactly as it was recorded on the real scale
  const trace = data.traces.fast[Math.floor(Math.random() * data.traces.fast.length)], start = performance.now();
  for (let age = 0; age < trace.lock; age = performance.now() - start) {
    const next = trace.points.findIndex(p => p[0] > age), grams = Math.round(item.grams * (next > 0 ? trace.points[next - 1][1] : 1) * Math.min(1, .25 + age / 260));
    screen({ mode: "weighing", grams });
    say(t("Weighing", "يزن"), kilos(grams) + t(" kg", " كجم"));
    await sleep(60);
    if (gone()) return;
  }
  screen({ mode: "checking", grams: item.grams });
  say(t("Looking", "ينظر"), kilos(item.grams) + t(" kg", " كجم"));
  $("bowl").classList.add("looking");
  await sleep(120);
  const seen = model.classify(modelView(frame.data, frame.width, frame.height, VIEW));
  await sleep(480);
  if (gone()) return;
  $("bowl").classList.remove("looking");

  const product = data.products.find(p => p.id === seen.label), percent = Math.round(seen.conf * 100);
  if (!product || seen.conf < .7 || seen.margin < .1) {
    screen({ mode: "unsure", grams: item.grams, reason: seen.label === "other" ? "Unknown item" : `Low match ${percent}%` });
    say(t("Not sure, not sold", "غير متأكد، فلا يبيع"), t("The seller chooses the item.", "يختار البائع الصنف بنفسه."), "no");
    $("paper").replaceChildren(Object.assign(document.createElement("p"), { className: "wait", textContent: t("No sale, no receipt", "لا بيع، فلا فاتورة") }));
    return;
  }
  const total = (Math.round(product.price_kg * item.grams / 10 + 1e-7) / 100).toFixed(2);
  screen({ mode: "result", grams: item.grams, id: product.id, name: product.name, price: product.price_kg, total, confidence: seen.conf, offline: !online });
  say(t(`${label(product.id)}, ${total} SAR`, `${label(product.id)}، ${total} ر.س`), t(`${percent}% sure`, `واثق بنسبة ${percent}%`), "yes");
  if (!online) waiting++;
  internet();
  print(product, item.grams, total);
}

function print(product, grams, total) {
  const now = new Date(), vat = (Math.round(total * 1500 / 115) / 100).toFixed(2), date = now.toLocaleString("en-GB", { day: "2-digit", month: "2-digit", year: "numeric", hour: "2-digit", minute: "2-digit" }).replace(",", "");
  const slip = document.createElement("article");
  slip.className = "slip";
  slip.innerHTML = `<div class="ink"><h2>${SHOP.name}</h2>
    <p>${t("Simplified tax invoice", "فاتورة ضريبية مبسطة")}</p>
    <p>${t("VAT number", "الرقم الضريبي")} <bdi>${SHOP.vat_number}</bdi></p>
    <p>${t("No.", "رقم")} ${number++} <bdi>${date}</bdi></p>
    <hr><p class="row"><b>${label(product.id)}</b><b>${total}</b></p><p class="row"><span>${kilos(grams)} ${t("kg", "كجم")} × ${product.price_kg}</span></p>
    <hr><p class="row"><span>${t("VAT 15%, included", "شامل الضريبة 15%")}</span><span>${vat}</span></p>
    <p class="row sum"><b>${t("Total SAR", "الإجمالي ر.س")}</b><b>${total}</b></p></div>
    <div class="qr">${qrSvg(zatcaCode(SHOP, now / 1000, total, vat))}</div>
    <p class="ink">${t("Trial only, not a real invoice", "للتجربة فقط، ليست فاتورة حقيقية")}</p>`;
  $("paper").replaceChildren(slip);
}

// A visitor's own photo is turned upside down first, because the camera on the scale hangs that way. It never leaves the browser.
async function ownPhoto(file) {
  const bitmap = await createImageBitmap(file), c = Object.assign(document.createElement("canvas"), { width: 640, height: 480 }), pen = c.getContext("2d");
  const k = Math.max(640 / bitmap.width, 480 / bitmap.height);
  pen.translate(640, 480); pen.rotate(Math.PI);
  pen.drawImage(bitmap, (640 - bitmap.width * k) / 2, (480 - bitmap.height * k) / 2, bitmap.width * k, bitmap.height * k);
  return c.toDataURL("image/jpeg", .9);
}

(async () => {
  internet();
  [data, model] = await Promise.all([fetch(app + "demo/data.json").then(r => r.json()), loadModel(app + "demo/"), ready]);
  show = makeScreen($("tft"));
  screen(last);
  const buttons = {};
  for (const i of data.items.filter(i => i.id !== "tray")) {
    const item = { ...i, name: NAMES[i.id], url: app + "demo/" + i.photo }, b = buttons[i.id] = document.createElement("button");
    b.type = "button";
    b.append(Object.assign(new Image(320, 240), { src: item.url, alt: "" }), item.name);
    b.onclick = () => put(item, b);
    $("items").append(b);
  }
  const own = document.createElement("button"), file = Object.assign(document.createElement("input"), { type: "file", accept: "image/*", hidden: true });
  own.type = "button";
  own.innerHTML = `<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 8h3l2-3h6l2 3h3v11H4z"/><circle cx="12" cy="13" r="3.5"/></svg>${t("Your photo", "صورة منك")}`;
  own.onclick = () => file.click();
  file.onchange = async () => {
    const [picked] = file.files;
    file.value = "";
    if (!picked) return;
    try { put({ grams: 250, name: t("Your photo", "صورتك"), url: await ownPhoto(picked) }, own); }
    catch { say(t("That file is not a photo", "هذا الملف ليس صورة"), "", "no"); }
  };
  $("items").append(own, file);
  say(t("The bowl is empty", "الوعاء فارغ"), t("Choose an item", "اختر صنفًا"));
  buttons[new URLSearchParams(location.search).get("item")]?.click();
})();
