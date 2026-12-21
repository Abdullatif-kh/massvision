// The Developer page: everything about the boards, the camera and the model in one place.
import { $, $$, el, state, get, send, request, command, toast, button, ofScale, download, ago, when } from "./core.js";
import { lineChart, sparkline } from "./charts.js";
import { guessRows, labelName } from "./station.js";
import { makeScreen, screenOf, ready } from "./screen.js";
import { installPanel } from "./install.js";

const TABS = { boards, weight, camera, model, install: installPanel, logs };
let timer = 0, hw = null, tick = null;

export function openDeveloper(part) {
  const tab = part in TABS ? part : "boards";
  closeDeveloper();
  $$("#devTabs button").forEach(b => { b.setAttribute("aria-pressed", b.dataset.tab === tab); b.onclick = () => { location.hash = "developer/" + b.dataset.tab; }; });
  if (!state.scale && ["boards", "weight", "camera"].includes(tab)) return $("#devPanel").replaceChildren(el("div", { class: "card" }, el("h2", {}, "No scale yet"), el("p", {}, el("a", { href: "#developer/install" }, "Install the firmware and pair a scale"), " to see it here.")));
  $("#devPanel").replaceChildren(TABS[tab]());
}
export function closeDeveloper() { clearTimeout(timer); tick = null; }

// Calls `show(hardware)` about twice a second while the tab is open
function live(show, every = 600) {
  const mine = tick = async () => {
    try { hw = await get(ofScale("hardware")); if (tick === mine) show(hw); } catch { /* shown by the header lamp */ }
    if (tick === mine) timer = setTimeout(mine, every);
  };
  mine();
}
const facts = (list, pairs) => list.replaceChildren(...pairs.filter(p => p[1] != null && p[1] !== "").map(([k, v]) => el("div", {}, el("dt", {}, k), el("dd", {}, String(v)))));
const uptime = s => s == null ? null : s < 3600 ? Math.round(s / 60) + " min" : (s / 3600).toFixed(1) + " h";
const card = (title, ...inside) => el("div", { class: "card" }, title && el("h2", {}, title), ...inside);

// ================================================================ boards
function boards() {
  const canvas = el("canvas", { class: "tft", "aria-label": "Screen of the scale" }), one = el("dl", { class: "facts" }), two = el("dl", { class: "facts" }), chart = el("div"), out = el("pre", { class: "out" }, "Results of the checks appear here.");
  const show = makeScreen(canvas), name = el("input", { value: state.scales.find(s => s.id === state.scale)?.name || "", maxLength: 40, "aria-label": "Name of the scale" });
  live(async h => {
    facts(one, [["State", h.online ? h.state || "Online" : "Offline, last seen " + ago(h.last_seen)], ["Firmware", h.fw], ["Wi-Fi", h.ssid], ["Signal", h.rssi && h.rssi + " dBm"], ["Address", h.ip], ["Running for", uptime(h.up)], ["Free memory", h.heap && h.heap + " KB"], ["Chip", h.bot_temp && Math.round(h.bot_temp) + " °C"]]);
    facts(two, h.link && h.cam ? [["Link", `ESP-NOW, channel ${h.ch}, ${h.sec ? "encrypted" : "not encrypted"}`], ["Chip", h.cam.temp && Math.round(h.cam.temp) + " °C"], ["Running for", uptime(h.cam.up)], ["Free memory", h.cam.heap && h.cam.heap + " KB"], ["Free PSRAM", h.cam.psram && h.cam.psram + " KB"], ["Clock", h.cam.cpu && h.cam.cpu + " MHz"]] : [["Link", h.online ? "The camera board does not answer" : "Unknown"]]);
    const s = await get(ofScale("station"));
    await ready; show(s.screen || screenOf(s, h));
  });
  get(ofScale("telemetry?minutes=60")).then(t => lineChart(chart, [{ name: "Scale board", colour: "#d8ed28", values: t.map(r => r.bot_temp) }, { name: "Camera board", colour: "#fff", values: t.map(r => r.cam_temp) }], { min: 20, max: 80, unit: "°", limit: 65, from: t[0] ? when(t[0].ts, { hour: "2-digit", minute: "2-digit" }) : "" })).catch(e => toast(e.message, true));
  const check = (label, op, arg, text) => button(label, async () => { out.textContent = "Working…"; try { out.textContent = text(await command(op, arg)); } catch (e) { out.textContent = e.message; } }, { wait: "Working…" });
  return el("div", { class: "stack" },
    el("div", { class: "ink boards" }, el("figure", {}, canvas, el("figcaption", {}, "The scale's own screen, live")),
      el("div", { class: "stack" }, el("div", {}, el("h2", {}, "Scale board"), el("p", { class: "fine" }, "ESP32, HX711 and load cell, ST7735S screen")), one, el("div", {}, el("h2", {}, "Camera board"), el("p", { class: "fine" }, "ESP32-S3 with OV5640. The model runs here.")), two)),
    el("div", { class: "two" }, el("div", { class: "ink" }, el("h2", {}, "Temperature, last hour"), chart),
      card("Checks", el("div", { class: "line" }, check("Camera board", "health", "", d => d.ok ? `The camera board answers. ${d.temp} °C, ${d.heap} KB free.` : "The camera board does not answer. Check its power."),
        check("Internet", "inet", "", d => d.ok ? `Internet works, ${d.ms} ms.` : "Wi-Fi is connected but the internet is not reachable."),
        check("microSD card", "sd", 128, d => `${d.verify ? "Passed" : "Data was damaged"}. ${d.type}, ${d.cardMB} MB. Write ${d.writeKBs} KB/s, read ${d.readKBs} KB/s.`),
        check("Screen colours", "tft", "colors", () => "Red, green, blue, yellow and white were shown."), check("All screens", "tft", "demo", () => "The scale now shows every screen, one after another."),
        check("Wi-Fi nearby", "scan", "", d => d.nets.map(n => `${n.s}, ${n.r} dBm${n.e ? "" : ", open"}`).join("\n") || "No 2.4 GHz network found."), check("Restart", "reboot", "", () => "The scale is restarting.")), out,
      el("form", { class: "line grow", onsubmit: async e => { e.preventDefault(); try { await send("PATCH", "scales/" + state.scale, { name: name.value.trim() }); toast("Name saved"); } catch (x) { toast(x.message, true); } } }, name, el("button", { class: "btn" }, "Rename")))));
}

// ================================================================ weight
function weight() {
  const big = el("b", {}, "–"), note = el("p", { class: "fine" }), numbers = el("dl", { class: "facts" }), canvas = el("canvas"), line = [], out = el("pre", { class: "out" }, "Take everything off the scale, then press Tare."), known = el("input", { inputMode: "decimal", value: "500", "aria-label": "Known weight in grams" });
  const mode = el("div", { class: "seg" }, ["fast", "accurate"].map(m => el("button", { "data-mode": m, onclick: async () => { try { await send("PATCH", "scales/" + state.scale, { weigh: m }); toast("Saved. The scale gets it with its next report."); } catch (e) { toast(e.message, true); } } }, m === "fast" ? "Fast" : "Careful")));
  live(h => {
    const grams = h.cal ? (h.delta || 0) / (h.factor || 1) : null;
    big.textContent = !h.online ? "–" : grams == null ? h.delta : (grams / 1000).toFixed(3);
    note.textContent = !h.online ? "The scale is offline." : h.cal ? (h.stable ? "kg, steady" : "kg") : "raw reading, not calibrated yet";
    facts(numbers, [["Raw", h.raw], ["Above zero", h.delta], ["Spread of 8 readings", h.range8], ["Counts per gram", h.factor?.toFixed(1)], ["Item detected at", h.thr]]);
    if (h.online) { line.push(grams ?? h.delta); if (line.length > 90) line.shift(); }
    sparkline(canvas, line);
    mode.querySelectorAll("button").forEach(b => b.setAttribute("aria-pressed", b.dataset.mode === h.config.weigh));
  });
  const run = (label, op, arg, text, kind) => button(label, async () => { out.textContent = "Working…"; try { out.textContent = text(await command(op, typeof arg === "function" ? arg() : arg)); } catch (e) { out.textContent = e.message; } }, { kind, wait: "Working…" });
  return el("div", { class: "stack" }, el("div", { class: "ink live" }, el("div", {}, el("p", { class: "weight" }, big), note, numbers), el("div", { class: "spark" }, canvas, el("p", {}, "Live reading. A flat line means a quiet load cell."))),
    el("div", { class: "two" }, card("Calibrate", el("ol", { class: "steps" }, el("li", {}, "Take everything off the scale."), el("li", {}, run("Tare", "tare", "", () => "Zero is set. Now place the known weight."), " sets zero."), el("li", {}, "Place something you know the weight of, 200 g or more."), el("li", {}, el("label", {}, "Its weight in grams", known), run("Calibrate", "cal", () => known.value, d => `Calibrated: ${d.factor.toFixed(1)} counts per gram. Check it with another item.`, "main"))), out),
      card("How it decides that the weight is steady", mode, el("p", {}, el("b", {}, "Fast"), " locks after four readings that agree within 10 g or 4%. In our tests it needed 0.67 s and was 1 g off (median), 2 g off in nine of ten."), el("p", {}, el("b", {}, "Careful"), " waits until the readings agree within 6 g or 3% for 0.6 s, about 2.5 s in total."),
        el("div", { class: "line" }, run("Learn the noise (20 s)", "noise", 20, d => `Noise ±${Math.round(d.p2p / 2)} counts. Items are detected above ${d.thr}.`)), el("p", { class: "fine" }, "Do this once with an empty scale after moving it to another place."))));
}

// ================================================================ camera
const urls = {};
async function photoUrl(id) { return urls[id] ??= URL.createObjectURL(await (await request(`photos/${id}.jpg`, { raw: true })).blob()); }
function camera() {
  const photo = el("div", { class: "photo empty" }, "Take a test photo to see what the camera sees."), text = el("div", { class: "stack" }), strip = el("div", { class: "strip" });
  const roi = { cx: 320, cy: 240, size: 480 }, frame = el("span", { class: "frame" }), sliders = {};
  const draw = () => { frame.style.cssText = `left:${(roi.cx - roi.size / 2) / 6.4}%;top:${(roi.cy - roi.size / 2) / 4.8}%;width:${roi.size / 6.4}%;height:${roi.size / 4.8}%`; };
  async function view(shot) {
    strip.querySelectorAll("button").forEach(b => b.setAttribute("aria-pressed", b.dataset.id === shot.id));
    photo.className = "photo" + (shot.photo ? " turned" : " empty");
    photo.replaceChildren(...(shot.photo ? [el("img", { src: await photoUrl(shot.id), alt: "Photo from the scale" }), frame] : ["No picture was kept for this shot."]));
    draw();
    const list = el("ol", { class: "guesses dark" }, guessRows(shot.top));
    const meter = (name, value, most, good) => { const bar = el("i"); bar.style.setProperty("--p", Math.min(100, value / most * 100) + "%"); return el("div", { class: good ? "" : "off" }, el("span", {}, name), bar, el("b", {}, String(value))); };
    text.replaceChildren(el("p", { class: "verdict" }, shot.reason), el("p", { class: "fine" }, shot.hint || ""), list,
      shot.mean != null ? el("div", { class: "meters" }, meter("Brightness", shot.mean, 255, shot.mean >= 40 && shot.mean <= 220), meter("Contrast", shot.std, 100, shot.std >= 14), meter("Sharpness", shot.sharp, 200, shot.sharp >= 30)) : "",
      el("p", { class: "fine" }, [shot.cam_ms && `Photo ${shot.cam_ms} ms`, shot.infer_ms && `model ${shot.infer_ms} ms`, when(shot.created)].filter(Boolean).join(", ")));
  }
  async function reload(pick) {
    const shots = await get(ofScale("shots?limit=16"));
    strip.replaceChildren(...await Promise.all(shots.map(async s => { const b = el("button", { "data-id": s.id, onclick: () => view(s) }, s.photo ? el("img", { class: "turned", src: await photoUrl(s.id), alt: s.reason }) : labelName(s.label || "none")); return b; })));
    const first = pick ? shots.find(s => s.id === pick) : shots[0];
    if (first) await view(first);
  }
  const fail = e => toast(e.message, true);
  reload().catch(fail);
  get(ofScale("hardware")).then(h => { [roi.cx, roi.cy, roi.size] = h.config.roi; for (const k in sliders) sliders[k].value = roi[k]; draw(); }).catch(fail);
  const slide = (key, name, min, max) => { const input = sliders[key] = el("input", { type: "range", min, max, step: 4, value: roi[key] }); input.oninput = () => { roi[key] = +input.value; const h = roi.size / 2; roi.cx = Math.max(h, Math.min(640 - h, roi.cx)); roi.cy = Math.max(h, Math.min(480 - h, roi.cy)); for (const k in sliders) if (k !== key) sliders[k].value = roi[k]; draw(); }; return el("label", {}, name, input); };
  return el("div", { class: "stack" }, el("div", { class: "two" }, card(null, photo, strip), card("Test photo", el("div", { class: "line" }, button("Take a photo", async () => { const d = await command("snap"); for (let i = 0; i < 12; i++) { const s = (await get(ofScale("shots?limit=1")))[0]; if (s?.id === d.diag_id && s.photo) break; await new Promise(r => setTimeout(r, 400)); } await reload(d.diag_id); }, { kind: "main", wait: "The camera is looking…" }), button("Clear photos", async () => { await send("DELETE", ofScale("shots")); photo.className = "photo empty"; photo.replaceChildren("No photos."); text.replaceChildren(); await reload(); }, { kind: "quiet" })), text)),
    card("Part of the picture the model looks at", el("p", { class: "fine" }, "The lime frame on the photo. Make it as large as the platform, no larger. The scale sends the change on to the camera board."), el("div", { class: "pairs three" }, slide("size", "Size", 64, 480), slide("cx", "Left and right", 32, 608), slide("cy", "Up and down", 32, 448)),
      el("div", { class: "line" }, button("Save", async () => { await send("PATCH", "scales/" + state.scale, { roi: [roi.cx, roi.cy, roi.size] }); toast("Saved"); }, { kind: "main" }))));
}

// ================================================================ model
const TRAINED = { cucumber: 196, banana: 139, orange: 122, tomato: 113, apple: 35, other: 289 };
function model() {
  const counts = el("div", { class: "choices" }), info = el("p", { class: "fine" }), toggle = el("input", { type: "checkbox" });
  let shot = null;
  function show(p) {
    toggle.checked = p.collect;
    info.textContent = `${p.collected} photos collected while selling.`;
    counts.replaceChildren(...Object.entries(p.labels).map(([label, n]) => button([labelName(label), el("small", {}, n === 1 ? "1 photo" : n + " photos")], async () => {
      if (!state.scale) throw Error("No scale yet");
      const d = await command("snap");
      for (let i = 0; ; i++) { try { shot = await send("POST", "photos", { shot: d.diag_id, label }); break; } catch (e) { if (i > 12) throw e; await new Promise(r => setTimeout(r, 400)); } }
      show(shot); toast(`Photo saved as ${labelName(label).toLowerCase()}`);
    }, { wait: "Taking the photo…" })));
  }
  get("photos").then(show).catch(e => toast(e.message, true));
  toggle.onchange = () => send("PUT", "photos/collect", { on: toggle.checked }).then(show).catch(e => toast(e.message, true));
  const most = Math.max(...Object.values(TRAINED)), step = (n, title, text) => el("li", {}, el("b", {}, title), el("span", {}, text));
  return el("div", { class: "stack" }, el("div", { class: "ink" }, el("h2", {}, "From photo to answer, on the chip"), el("ol", { class: "flow" },
      step(1, "Photo", "The OV5640 takes a JPEG when the item has landed."), step(2, "Crop", "The square around the platform becomes 128 × 128 pixels."), step(3, "Model", "MobileNetV2, width 0.35. All weights are 8-bit integers: 649 KB, 292 ms."),
      step(4, "Decide", "Sold at once from 85% with a clear lead. From 70% a second photo must agree."), step(5, "Send", "Only the name and the certainty leave the chip, not the photo."))),
    el("div", { class: "two" }, card("What it learned from", el("p", {}, "894 photos taken with this camera on this scale. \u201cNot fruit\u201d teaches it to refuse hands, phones and empty bags."), el("div", {}, Object.entries(TRAINED).map(([label, n]) => { const fill = el("i"); fill.style.width = n / most * 100 + "%"; return el("div", { class: "rank plain" }, el("span", {}, labelName(label)), el("b", {}, n), el("span", { class: "bar" }, fill)); })),
      el("p", { class: "fine" }, "On 167 photos it had never seen, 166 answers were right and none was sold as the wrong item. Only 4 of them were apples, so apples need more photos.")),
      card("Teach it with your own photos", el("p", {}, "Put an item on the scale and press its name. Turn it and move it between photos."), counts, el("label", { class: "check" }, toggle, "Also keep a photo of every item while selling"), info,
        el("div", { class: "line" }, button("Download photos and labels", async () => download(await (await request("photos.zip", { raw: true })).blob(), "massvision-photos.zip"), { wait: "Preparing…" })), el("p", { class: "fine" }, "The ZIP is what model/train.py reads. After training, install the new camera firmware."))));
}

// ================================================================ logs
function logs() {
  const box = el("div", { class: "logbox", tabIndex: 0 }), level = el("select", { "aria-label": "Level" }, ["info", "warn", "error", "debug"].map(l => el("option", { value: l }, { info: "Everything", warn: "Warnings", error: "Errors", debug: "With details" }[l]))), src = el("select", { "aria-label": "Source" }, el("option", { value: "" }, "All sources"), ["server", "scale", "camera", "app", "gateway"].map(s => el("option", { value: s }, labelName(s))));
  let last = 0;
  const mine = tick = async () => {
    try {
      const news = await get(`logs?since=${last}&level=${level.value}${src.value ? "&src=" + src.value : ""}`);
      if (tick !== mine) return;
      const end = box.scrollHeight - box.scrollTop - box.clientHeight < 60;
      for (const e of news.entries) { last = Math.max(last, e.seq); box.append(el("div", { class: e.level }, `${when(e.t, { hour: "2-digit", minute: "2-digit", second: "2-digit" })}  ${e.src.padEnd(7)} ${e.msg}`)); }
      while (box.childElementCount > 1500) box.firstChild.remove();
      if (end) box.scrollTop = box.scrollHeight;
    } catch { /* next time */ }
    timer = setTimeout(mine, 1200);
  };
  const again = () => { last = 0; box.replaceChildren(); clearTimeout(timer); mine(); };
  level.onchange = src.onchange = again;
  mine();
  return el("div", { class: "stack" }, el("div", { class: "line tools" }, level, src, button("Copy", async () => { await navigator.clipboard.writeText(box.innerText); toast("Copied"); }), button("Clear", async () => { await send("DELETE", "logs"); again(); })), box);
}
