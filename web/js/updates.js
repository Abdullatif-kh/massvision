// Updates over Wi-Fi: what runs on every board, and one button that brings everything up to date.
import { state, el, get, send, button, toast } from "./core.js";
import { ownModel } from "./teach.js";

const PART = { scale: "Scale board", camera: "Camera board", model: "What the camera knows" };
const STATE = { ok: ["ok", "Up to date"], old: ["wait", "Update ready"], cable: ["bad", "Needs the cable once"], unknown: ["", "Unknown"] };

export function updates() {
  const list = el("div", { class: "stack" }), top = el("div", { class: "ink" });
  let timer = 0, shown = "";
  async function load() {
    clearTimeout(timer);
    let busy = false;
    try {
      const u = await get("updates"), key = JSON.stringify(u);
      busy = u.scales.some(s => s.busy.length);
      if (key !== shown) { shown = key; draw(u); }
    } catch (e) { if (!shown) toast(e.message, true); }
    if (list.isConnected || !shown) timer = setTimeout(() => list.isConnected && load(), busy ? 1500 : 5000);
  }
  function draw(u) {
    const old = u.scales.filter(s => Object.values(s.parts).includes("old")).length;
    top.replaceChildren(el("h2", {}, `Version ${u.version}`), el("p", {}, !u.scales.length ? "No scale yet." : old ? "There is something new for your scales. An update takes one to three minutes per scale; it cannot sell during that time." : "Your scales run what this server has."),
      el("p", { class: "fine" }, "An interrupted update does no harm: a board starts the new firmware only if every byte arrived, and returns to the old one if the new one cannot reach the server."));
    list.replaceChildren(...u.scales.map(s => {
      const parts = Object.values(s.parts), can = parts.includes("old"), first = s.busy[0];
      return el("div", { class: "card" }, el("div", { class: "head" }, el("h2", { "data-raw": "" }, s.name), el("i", { class: "pill " + (s.online ? "ok" : "bad") }, s.online ? "Online" : "Offline")),
        el("div", {}, Object.entries(PART).map(([k, name]) => { const waiting = s.busy.includes(k), [kind, text] = waiting ? ["wait", k === first ? "Updating…" : "Next"] : STATE[s.parts[k]]; return el("div", { class: "row" }, el("span", {}, el("b", {}, name), k !== "model" && s.installed[k] && el("small", {}, s.installed[k].match(/\d+\.\d+\.\d+/)?.[0] || "")), el("i", { class: "pill " + kind }, text)); })),
        s.busy.length ? el("p", { class: "note", role: "status" }, "Leave the scale switched on. This page shows when it is done.") : "",
        s.problem ? el("p", { class: "poor", role: "status" }, s.problem) : "",
        parts.includes("cable") ? el("p", {}, "Older firmware cannot update itself yet. Install the new one with the USB cable this one time; from then on it works without. ", el("a", { href: "#developer/install" }, "Install with the cable")) : "",
        can && !s.online && !s.busy.length ? el("p", { class: "note" }, "The scale is off or not connected. Switch it on, then update it here.") : "",
        el("div", { class: "line" }, state.demo && !s.online && button("Turn on the ESP32", async () => { dispatchEvent(new Event("power-on")); await new Promise(r => setTimeout(r, 3500)); await load(); }, { wait: "Connecting…" }), (() => { const b = button("Update this scale", async () => { await send("POST", `scales/${s.id}/update`); await load(); }, { kind: "main", wait: "Starting…" }); b.disabled = !can || !s.online || !!s.busy.length; return b; })()));
    }));
  }
  load();
  return el("div", { class: "stack" }, top, list, el("div", { class: "card" }, el("h2", {}, "Model on this server"), ownModel(load)));
}
