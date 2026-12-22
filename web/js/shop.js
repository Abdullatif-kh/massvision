// The shop itself: receipt details, scales, receipts, staff.
import { $, el, state, get, send, toast, money, when, ago, confirmed } from "./core.js";
import { showReceipt } from "./receipt.js";
import { signOut } from "./app.js";
import { showPosCard } from "./connect.js";
import { showBackup } from "./backup.js";

export async function openShop() {
  showPosCard($("#posCard")); showBackup($("#backupCard"));
  try {
    const [shop, receipts, staff, scales] = await Promise.all([get("shop"), get("receipts?limit=100"), get("staff"), get("scales")]);
    $("#shopName").value = shop.name; $("#shopVat").value = shop.vat_number; $("#shopNote").value = shop.note;
    $("#scaleList").replaceChildren(...(scales.length ? scales.map(scaleRow) : [el("p", {}, "No scale yet. ", el("a", { href: "#developer/install" }, "Install one"))]));
    $("#receiptList").replaceChildren(...(receipts.length ? receipts.map(r => el("button", { class: "row", onclick: async () => showReceipt(await get("receipts/" + r.id)) }, el("span", {}, el("b", {}, "No. " + r.number), `${when(r.created)}, ${r.payment}`), el("b", {}, money(r.total)))) : [el("p", { class: "fine" }, "Receipts appear here when a customer pays on the Station page.")]));
    $("#staffList").replaceChildren(...staff.map(u => el("div", { class: "row" }, el("span", {}, el("b", { "data-raw": "" }, u.username), u.role), u.username !== state.user.username && el("button", { class: "linkish", onclick: async () => {
      if (!await confirmed(`Remove ${u.username}?`, "Remove")) return;
      try { await send("DELETE", "staff/" + encodeURIComponent(u.username)); openShop(); } catch (e) { toast(e.message, true); }
    } }, "Remove"))));
  } catch (e) { toast(e.message, true); }
}
export const scaleRow = s => el("div", { class: "row" }, el("span", {}, el("b", {}, s.name), s.type === "gateway" ? "Gateway" : s.gateway ? "through gateway " + s.gateway : s.id), el("span", {}, !s.online && s.last_seen ? el("small", {}, ago(s.last_seen)) : "", el("i", { class: "pill " + (s.online ? "ok" : "") }, s.online ? "Online" : "Offline")));

$("#shopForm").onsubmit = async e => {
  e.preventDefault();
  try { await send("PUT", "shop", { name: $("#shopName").value, vat_number: $("#shopVat").value.trim(), note: $("#shopNote").value }); toast("Saved"); } catch (err) { toast(err.message, true); }
};
$("#staffForm").onsubmit = async e => {
  e.preventDefault();
  try { await send("POST", "staff", { username: $("#staffName").value.trim(), password: $("#staffPass").value, role: $("#staffRole").value }); e.target.reset(); toast("Account created"); openShop(); } catch (err) { toast(err.message, true); }
};
$("#logout").onclick = signOut;
