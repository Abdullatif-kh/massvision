// Teaching the camera a new item, step by step: choose it, take the photos the page asks for, train, load the new model.
import { el, state, get, send, request, command, toast, button, picture, download, chooseFile, confirmed } from "./core.js";
import { labelName } from "./station.js";

const EACH = 5, REPO = "https://github.com/Abdullatif-kh/massvision/blob/main/", COLAB = "https://colab.research.google.com/github/Abdullatif-kh/massvision/blob/main/model/train.ipynb";
// What the photos have to show, because this is what happens at a counter. A model only knows the situations it has seen.
const ITEM = [
  ["plain", "On its own", "Put one piece in the middle. After every photo take it off and put it down again.", '<circle cx="24" cy="24" r="9"/>'],
  ["turned", "Turned", "The same piece, turned a little further before every photo: other side, stem up, stem down.", '<circle cx="24" cy="24" r="9"/><path d="M10 24a14 14 0 0 1 24-10m1-6v7h-7"/>'],
  ["edge", "Near the edge", "Left, right, front and back of the platform.", '<circle cx="35" cy="15" r="8"/><path d="M24 24l-8 8m0-6v6h6"/>'],
  ["several", "Two or three together", "A few pieces of the same item, arranged differently every time.", '<circle cx="17" cy="28" r="8"/><circle cx="32" cy="28" r="8"/><circle cx="24" cy="15" r="8"/>'],
  ["bag", "In a bag", "In the thin bag your customers use. Smooth it, crumple it, tie it.", '<path d="M14 18h20l3 20H11zM18 18c0-9 12-9 12 0"/><circle cx="24" cy="29" r="5"/>'],
  ["dim", "In low light", "Switch a lamp off or shade the platform with a piece of cardboard.", '<path d="M31 29A13 13 0 1 1 21 11a10 10 0 0 0 10 18z"/>'],
  ["bright", "In bright light", "Switch every lamp on, or let the sun in.", '<circle cx="24" cy="24" r="7"/><path d="M24 7v5M24 36v5M7 24h5M36 24h5M12 12l3 3M33 33l3 3M36 12l-3 3M15 33l-3 3"/>'],
  ["mixed", "Other pieces", "Small, big, riper, greener: every photo a different piece.", '<circle cx="14" cy="28" r="5"/><circle cx="31" cy="26" r="11"/>'],
];
const OTHER = [
  ["empty", "Empty platform", "Nothing on it. Move the platform a little between photos.", '<ellipse cx="24" cy="26" rx="16" ry="8"/>'],
  ["bag", "Empty bag", "Only the bag, smooth and crumpled.", '<path d="M14 18h20l3 20H11zM18 18c0-9 12-9 12 0"/>'],
  ["things", "Things that are not for sale", "Keys, a phone, a cup, a purse.", '<rect x="16" y="9" width="16" height="30" rx="3"/><path d="M22 34h4"/>'],
  ["goods", "Goods the camera should not name", "Whatever else you sell and choose by hand.", '<path d="M12 20h24l-3 18H15zM18 20l3-9M30 20l-3-9"/>'],
];
const icon = path => { const s = el("span", { class: "pose", "aria-hidden": "true" }); s.innerHTML = `<svg viewBox="0 0 48 48">${path}</svg>`; return s; };
const plan = label => label === "other" ? OTHER : ITEM;
const taken = (p, label, situation) => p.steps[label]?.[situation] || 0;

// One plain sentence about the photo that was just taken
function verdict(seen, situation) {
  if (seen.mean == null) return ["good", "Saved."];
  if (seen.mean < 15) return ["poor", "Saved, but almost black. Give it a little light and take this one again."];
  if (seen.mean > 235) return ["poor", "Saved, but almost white. Take the lamp away from the lens and take this one again."];
  if (seen.sharp < 20 && situation !== "dim" && situation !== "empty") return ["poor", "Saved, but blurred. Wait until the item lies still and take this one again."];
  if (situation === "dim" && seen.mean > 120) return ["", "Saved. It is still quite bright: make it darker for the next one."];
  if (situation === "bright" && seen.mean < 90) return ["", "Saved. It is not very bright yet: add light for the next one."];
  return ["good", "Good photo."];
}

export function teach() {
  const box = el("div", { class: "stack" });
  let label = "", pose = null, last = null;
  const reload = async () => draw(await get("photos"));
  const card = (n, title, ...inside) => el("section", { class: "card step" }, el("b", { class: "num", "aria-hidden": "true" }, String(n)), el("div", { class: "stack" }, el("h2", {}, title), ...inside));

  function draw(p) {
    const labels = Object.entries(p.labels), done = l => plan(l).every(([k]) => taken(p, l, k) >= EACH);
    if (!(label in p.labels)) label = labels.map(([l]) => l).find(l => !p.known.includes(l)) || ("apple" in p.labels ? "apple" : labels[0][0]);         // a new product first, otherwise the one with the fewest photos
    const choose = el("div", { class: "choices" }, labels.map(([l, n]) => el("button", { type: "button", "aria-pressed": String(l === label), onclick: () => { label = l; pose = null; last = null; draw(p); } }, labelName(l), el("small", {}, done(l) ? "All photos taken" : p.known.includes(l) ? n ? `Already known, ${n} new photos` : "Already known" : `${n} photos`))),
      el("a", { class: "new", href: "#products/new" }, "+ New item", el("small", {}, "Add it as a product")));
    const parts = [el("div", { class: "ink" }, el("h2", {}, "Teach the camera a new fruit"), el("p", {}, "The camera learns from photos taken on your own scale. The page says what to photograph, you put the item down and press the button: 40 photos, about ten minutes."), el("p", {}, "A model only recognises what it has seen. That is why it needs the item with and without a bag, in low and in bright light, turned and moved.")),
      card(1, "Choose the item", choose)];
    {
      const poses = plan(label);
      pose = poses.some(([k]) => k === pose) ? pose : (poses.find(([k]) => taken(p, label, k) < EACH) || poses[0])[0];
      const [key, title, text, art] = poses.find(([k]) => k === pose), n = taken(p, label, key), all = poses.reduce((a, [k]) => a + Math.min(EACH, taken(p, label, k)), 0), fill = el("i");
      fill.style.width = all / (poses.length * EACH) * 100 + "%";
      const shoot = button("Take the photo", async () => {
        if (!state.scale) throw Error("No scale yet");
        const shot = await command("snap");
        let reply;
        for (let i = 0; ; i++) { try { reply = await send("POST", "photos", { shot: shot.diag_id, label, situation: key }); break; } catch (e) { if (i > 12 || e.status !== 404) throw e; await new Promise(r => setTimeout(r, 400)); } }
        last = { id: reply.id, seen: verdict(reply.seen || {}, key), url: URL.createObjectURL(await (await request(`photos/${reply.id}.jpg`, { raw: true })).blob()) };
        if (taken(reply, label, key) >= EACH && !last.seen[0].includes("poor")) { const next = poses.find(([k]) => taken(reply, label, k) < EACH); if (next) pose = next[0]; }
        draw(reply);
        box.querySelector(".shoot .btn")?.focus({ preventScroll: true });
      }, { kind: "main big", wait: "Hold still, taking the photo…" });
      parts.push(card(2, "Take the photos",
        el("div", { class: "progress" }, el("span", { class: "bar thick" }, fill), el("b", {}, `${all} of ${poses.length * EACH}`)),
        el("div", { class: "poses", role: "group", "aria-label": "Situations" }, poses.map(([k, name, , path]) => { const have = taken(p, label, k); return el("button", { type: "button", class: have >= EACH ? "full" : "", "aria-pressed": String(k === pose), onclick: () => { pose = k; last = null; draw(p); } }, icon(path), el("b", {}, name), el("small", {}, have >= EACH ? "Done" : `${have} of ${EACH}`)); })),
        el("div", { class: "shoot" }, el("div", { class: "stack" }, el("div", { class: "line" }, icon(art), el("h3", {}, title)), el("p", {}, text), el("div", { class: "line" }, shoot, el("span", { class: "dots", "aria-hidden": "true" }, Array.from({ length: EACH }, (_, i) => el("i", { class: i < n ? "on" : "" }))))),
          el("div", { class: "photo" + (last ? "" : " empty") }, last ? el("img", { class: "turned", src: last.url, alt: "Photo from the scale" }) : "The photo appears here.")),
        last && el("div", { class: "line", role: "status" }, el("p", { class: last.seen[0] }, last.seen[1]), button("Undo", async () => { const reply = await send("DELETE", "photos/" + last.id); last = null; draw(reply); }, { kind: "quiet" })),
        label !== "other" && el("p", { class: "fine" }, "Then do the same for \u201cNot fruit\u201d, with four short steps. It keeps the scale from selling an empty bag.")));
    }
    parts.push(card(3, "Train", el("p", {}, "Download your photos, open the training page and give it the file. It runs on Google's computers for free and takes about 20 minutes. Our 751 photos are added by themselves, so the camera also keeps what it already knows."),
        el("div", { class: "line" }, button("Download my photos", async () => download(await (await request("photos.zip", { raw: true })).blob(), "massvision-photos.zip"), { kind: "main", wait: "Preparing…" }), el("a", { class: "btn", href: COLAB, target: "_blank", rel: "noopener" }, "Open the training page")),
        el("p", { class: "fine" }, "On your own computer: ", el("code", {}, "python model/train.py --photos massvision-photos.zip"), ". The photos then never leave it. ", el("a", { href: REPO + "docs/model.md#teach-it-a-new-fruit", target: "_blank", rel: "noopener" }, "Guide"))),
      card(4, "Load the new model", el("p", {}, "The training gives you a file that ends in .mvmodel. Choose it here, then send it to the scale with one button."), ownModel()));
    const toggle = el("input", { type: "checkbox", checked: p.collect });
    toggle.onchange = () => send("PUT", "photos/collect", { on: toggle.checked }).then(draw).catch(e => toast(e.message, true));
    parts.push(el("div", { class: "card" }, el("h2", {}, "Learn while selling"), el("label", { class: "check" }, toggle, "Keep a photo of every item that is sold"), el("p", { class: "fine" }, `${p.collected} photos so far. They are in the ZIP too, for you to look through. Training uses only the photos you took above.`)));
    box.replaceChildren(...parts);
  }
  reload().catch(e => toast(e.message, true));
  return box;
}

// The model the scales should run, and choosing another one
export function ownModel(changed) {
  const box = el("div", { class: "stack" });
  const draw = m => box.replaceChildren(el("div", { class: "row" }, el("span", {}, el("b", {}, m.own ? "Your own model" : "The model that comes with MassVision"), el("small", {}, m.own && m.accuracy ? `${(m.accuracy * 100).toFixed(1)}% right on photos it had not seen` : "")), el("span", { class: "names" }, m.labels.filter(l => l !== "other").map(l => el("i", { class: "tag" }, labelName(l))))),
    ...(m.missing?.length ? [el("p", { class: "note" }, `Not on the Products page yet, so not for sale: ${m.missing.join(", ")}`)] : []),
    el("div", { class: "line" }, button("Choose the .mvmodel file", async () => { const file = await chooseFile(".mvmodel"); if (!file) return; draw(await request("model", { method: "POST", body: file, type: "application/octet-stream" })); toast("The model is on the server. Now send it to the scale."); changed?.(); }, { wait: "Checking the file…" }),
      !changed && el("a", { class: "btn", href: "#developer/updates" }, "Send it to the scale"), m.own && button("Back to the original", async () => { if (!await confirmed("Go back to the original model?", "Go back")) return; draw(await send("DELETE", "model")); changed?.(); }, { kind: "quiet" })));
  get("model").then(draw).catch(e => toast(e.message, true));
  return box;
}
