// Backup and restore, on the Shop page.
import { el, state, get, request, toast, dialog, button, busy, download, chooseFile, ago, when } from "./core.js";

const day = { day: "numeric", month: "long", year: "numeric", hour: "2-digit", minute: "2-digit" };
const size = n => n < 1e6 ? Math.max(1, Math.round(n / 1e3)) + " KB" : (n / 1e6).toFixed(1) + " MB";

export async function showBackup(box) {
  const { last, copies } = await get("backups").catch(() => ({ copies: [] })), photos = el("input", { type: "checkbox" });
  const old = !last || Date.now() / 1000 - last > 30 * 86400;
  const save = async (path, name) => { download(await (await request(path, { raw: true })).blob(), name); };
  box.replaceChildren(el("div", { class: "head" }, el("h2", {}, "Backup"), el("i", { class: "pill " + (old ? "wait" : "ok") }, last ? "Last download " + ago(last) : "Never downloaded")),
    el("p", {}, "One file with everything: products, sales, receipts, staff and scales. If this computer breaks, a new one goes on from here."),
    el("div", { class: "line" }, button("Download backup", async () => { await save("backup" + (photos.checked ? "?photos=true" : ""), `massvision-backup-${new Date().toISOString().slice(0, 10)}.zip`); toast("Keep this file private, for example on a USB stick in the office."); showBackup(box); }, { kind: "main", wait: "Preparing…" }), button("Restore", async () => { const file = await chooseFile(".zip"); if (file) await check(file); })),
    el("label", { class: "check" }, photos, "Include the photos taken for teaching"),
    copies.length ? el("details", {}, el("summary", {}, `Automatic copies on this server (${copies.length})`), el("p", { class: "fine" }, "One a day, the last seven are kept. They help after a mistake, not after a broken disk."), copies.map(c => el("div", { class: "row" }, el("span", {}, el("b", {}, when(c.created, day)), c.name.startsWith("before") ? "before a restore" : size(c.size)), button("Restore", async () => check(await (await request("backups/" + c.name, { raw: true })).blob()))))) : el("p", { class: "fine" }, "A copy is also made by itself every day once there are sales."));
}

async function check(file) {
  const call = apply => request("restore" + (apply ? "?apply_now=true" : ""), { method: "POST", body: file, type: "application/zip" });
  const { backup: b, now } = await call(false), sure = el("input", { type: "checkbox" }), go = el("button", { class: "btn main", disabled: true }, "Restore this backup");
  sure.onchange = () => { go.disabled = !sure.checked; };
  const line = (name, a, c) => el("tr", {}, el("th", {}, name), el("td", {}, String(a)), el("td", {}, String(c)));
  dialog(close => {
    go.onclick = () => busy(go, "Restoring…", async () => { await call(true); close(); toast("Restored. The page starts again."); setTimeout(() => location.reload(), 1200); });
    return [el("h2", {}, b.shop ? `Backup of ${b.shop}` : "Backup"), el("p", {}, `Made on ${when(b.created, day)}`),
      el("table", { class: "plain" }, el("thead", {}, el("tr", {}, el("th"), el("th", {}, "In the backup"), el("th", {}, "Here now"))), el("tbody", {}, line("Products", b.products, now.products), line("Sales", b.sales, now.sales), line("Receipts", b.receipts, now.receipts))),
      now.sales > b.sales && el("p", { class: "note" }, `${now.sales - b.sales} newer sales are here that the backup does not have. They will be gone.`),
      el("p", {}, "What is here now is replaced. A copy of it is kept on the server first, so you can go back."), el("label", { class: "check" }, sure, "Yes, replace everything"), el("div", { class: "line" }, go, el("button", { class: "btn quiet", onclick: () => close() }, "Close"))];
  });
}
