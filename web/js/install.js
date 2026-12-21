// Installing the firmware from the browser (Chrome or Edge, over USB) and pairing a scale with this server.
import { $, el, state, send, toast, button, get } from "./core.js";
import { loadScales } from "./app.js";
import { scaleRow } from "./shop.js";

const BOARDS = {
  scale: { name: "Scale board", chip: "ESP32", text: "ESP32-WROOM-32 with HX711 and screen", baud: 460800, files: [["scale-bootloader.bin", 0x1000], ["scale-partitions.bin", 0x8000], ["scale-boot.bin", 0xe000], ["scale-app.bin", 0x10000]] },
  camera: { name: "Camera board", chip: "ESP32-S3", text: "ESP32-S3 N16R8 with OV5640. Use the USB port marked UART or COM.", baud: 460800, files: [["camera-bootloader.bin", 0x0], ["camera-partitions.bin", 0x8000], ["camera-app.bin", 0x10000]] },
};
const usable = "serial" in navigator;
const wait = ms => new Promise(r => setTimeout(r, ms));

const openPort = () => navigator.serial.requestPort({ filters: [0x10c4, 0x1a86, 0x303a, 0x0403].map(usbVendorId => ({ usbVendorId })) })          // CP2102, CH340/CH343, Espressif, FTDI
  .catch(() => { throw Error("No board was chosen. If the list was empty, try another USB cable: many only charge."); });

export async function flash(kind, say) {
  const board = BOARDS[kind], port = await openPort(), { ESPLoader, Transport } = await import("../vendor/esptool.js");
  const transport = new Transport(port), log = [];
  try {
    say("Connecting to the board…", 0);
    const files = await Promise.all(board.files.map(async ([file, address]) => {
      const r = await fetch("firmware/" + file);
      if (!r.ok) throw Error("The firmware files are missing on this server");
      return { data: new Uint8Array(await r.arrayBuffer()), address };
    }));
    const loader = new ESPLoader({ transport, baudrate: board.baud, terminal: { clean() {}, writeLine: t => log.push(t), write: t => log.push(t) } });
    try { await loader.main(); } catch { throw Error("The board did not answer. Hold its BOOT button, press Install again and let go when the bar moves."); }
    const chip = loader.chip.CHIP_NAME;
    if (chip !== board.chip) throw Error(`This is an ${chip}. The ${board.name.toLowerCase()} needs an ${board.chip}. Nothing was changed.`);
    const total = files.reduce((n, f) => n + f.data.length, 0), before = files.map((_, i) => files.slice(0, i).reduce((n, f) => n + f.data.length, 0));
    await loader.writeFlash({ fileArray: files, flashMode: "keep", flashFreq: "keep", flashSize: "keep", eraseAll: false, compress: true,
      reportProgress: (i, done, size) => say("Writing. Do not unplug the board.", (before[i] + done / size * files[i].data.length) / total) });
    await loader.after("hard_reset");
    say(`Done. The ${board.name.toLowerCase()} is starting.`, 1);
  } catch (e) { console.warn(log.join("\n")); throw e; }
  finally { await transport.disconnect().catch(() => {}); }
}

// One line out, one line back: the scale answers FS:OK or FS:ERROR. The Wi-Fi password goes over the cable only, never to the server.
export async function pair(settings) {
  const port = await openPort();
  await port.open({ baudRate: 115200 });
  let buffer = "";
  const reader = port.readable.getReader(), writer = port.writable.getWriter(), decoder = new TextDecoder();
  (async () => { try { for (;;) { const { value, done } = await reader.read(); if (done) break; buffer += decoder.decode(value, { stream: true }); } } catch { /* unplugged */ } })();
  const say = text => writer.write(new TextEncoder().encode(text + "\n"));
  const answer = async (pattern, seconds) => { for (let i = 0; i < seconds * 10; i++) { const m = buffer.match(pattern); if (m) return m; await wait(100); } };
  try {
    await port.setSignals({ dataTerminalReady: false, requestToSend: false });
    let found = null;
    for (let i = 0; i < 6 && !found; i++) { await say("FS?"); found = await answer(/FS:HELLO:scale/, 2); }                         // it may still be starting
    if (!found) throw Error("The scale did not answer. Is this the scale board, and is the firmware installed?");
    buffer = "";
    await say("FS:CONFIG:" + JSON.stringify(typeof settings === "function" ? await settings() : settings));
    const m = await answer(/FS:(OK|ERROR):([^\r\n]*)[\r\n]/, 6);
    if (m?.[1] !== "OK") throw Error(m ? "The scale refused the settings: " + m[2] : "The scale did not confirm the settings");
  } finally { await reader.cancel().catch(() => {}); reader.releaseLock(); writer.releaseLock(); await port.close().catch(() => {}); }
}

export function installPanel() {
  const cannot = !usable && el("p", { class: "note" }, "Installing from the browser needs Chrome or Edge on a computer. On this browser, download the files from the ", el("a", { href: "https://github.com/Abdullatif-kh/massvision/releases" }, "releases page"), " and follow the firmware guide.");
  const flasher = kind => {
    const board = BOARDS[kind], text = el("p", { class: "fine", role: "status" }), bar = el("i"), meter = el("span", { class: "bar thick", hidden: true }, bar);
    const say = (t, part) => { text.textContent = t; meter.hidden = false; bar.style.width = part * 100 + "%"; };
    const go = button("Install", async () => { try { await flash(kind, say); } catch (e) { text.textContent = e.message; throw e; } }, { kind: "main", wait: "Installing…" });
    go.disabled = !usable;
    return el("li", {}, el("b", {}, board.name), el("p", {}, board.text), el("div", { class: "line" }, go), meter, text);
  };
  const field = (label, more = {}) => { const input = el("input", { required: true, ...more }); return [el("label", {}, label, input), input]; };
  const [nameRow, name] = field("Name of the scale", { value: "Counter 1", maxLength: 40 }), [wifiRow, wifi] = field("Wi-Fi name (2.4 GHz)", { maxLength: 32 }), [passRow, pass] = field("Wi-Fi password", { type: "password", required: false, autocomplete: "off" }), [serverRow, server] = field("Server address", { value: location.origin + location.pathname.replace(/\/(index\.html)?$/, "") });
  const go = el("button", { class: "btn main", disabled: !usable || state.demo }, "Connect and pair");
  const slug = text => { const s = text.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, ""); return s.length < 3 ? "scale-" + (s || "1") : s.slice(0, 40); };
  const pairForm = el("form", { class: "stack", onsubmit: async e => {
    e.preventDefault(); go.disabled = true; go.textContent = "Pairing…";
    try {
      const url = server.value.trim().replace(/\/$/, ""), id = slug(name.value);
      if (/\/\/(localhost|127\.)/.test(url)) throw Error("The scale cannot reach \u201clocalhost\u201d. Use this computer's address in your network, for example http://192.168.1.20:8000");
      await pair(async () => ({ ssid: wifi.value, password: pass.value, server: url, device_id: id, token: (await send("POST", "scales", { id, name: name.value.trim() })).token }));
      pass.value = ""; toast("Paired. The scale connects in a few seconds."); state.scale = id; await loadScales();
    } catch (x) { toast(x.message, true); }
    go.disabled = false; go.textContent = "Connect and pair";
  } }, nameRow, wifiRow, passRow, serverRow, go, el("p", { class: "fine" }, state.demo ? "Pairing needs your own server: this online demo has none. Installing the firmware above does work." : "The Wi-Fi password goes to the scale over the cable. It is not sent to the server."));
  const list = el("div"), result = el("pre", { class: "out", hidden: true });
  const refresh = () => get("scales").then(all => list.replaceChildren(...all.map(s => { const row = scaleRow(s); if (!s.gateway && !state.demo) row.append(button("Remove", async () => { await send("DELETE", "scales/" + s.id); await loadScales(); refresh(); }, { kind: "quiet" })); return row; }))).catch(() => {});
  refresh();
  return el("div", { class: "stack" }, cannot, el("div", { class: "two" },
    card2("1. Install the firmware", el("p", {}, "Plug one board into this computer with a USB data cable, press Install and choose the board in the list that opens. It takes about a minute and keeps an existing calibration and pairing."), el("ol", { class: "flash" }, flasher("scale"), flasher("camera"))),
    card2("2. Pair the scale", el("p", {}, "Tells the scale board which Wi-Fi and which server to use. The camera board needs no pairing: the two find each other."), pairForm)),
  el("div", { class: "two" }, card2("Connected devices", list), card2("Several scales in one shop?", el("p", {}, "A gateway is a small computer in the shop that runs this same server. The scales talk to it, and it sends the results on to the cloud. The shop goes on working when the internet is down."),
    el("div", { class: "line" }, button("Create a gateway token", async () => {
      if (state.demo) throw Error("Needs your own server");
      const { token } = await send("POST", "scales", { id: "gateway-" + Math.random().toString(36).slice(2, 6), name: "Shop gateway", type: "gateway" });
      result.hidden = false; result.textContent = `MASSVISION_UPSTREAM_URL=${server.value}\nMASSVISION_UPSTREAM_TOKEN=${token}`; refresh();
    })), result, el("p", { class: "fine" }, "Put these two lines in the .env file of the gateway. The token is shown only once."))));
}
const card2 = (title, ...inside) => el("div", { class: "card" }, el("h2", {}, title), ...inside);
