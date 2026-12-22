// Installing the firmware from the browser (Chrome or Edge, over USB) and pairing a scale with this server.
import { $, el, state, send, toast, button, get } from "./core.js";
import { loadScales } from "./app.js";
import { scaleRow } from "./shop.js";

const BOARDS = {
  scale: { name: "Scale board", chip: "ESP32", text: "ESP32-WROOM-32 with HX711 and screen", baud: 460800, files: [["scale-bootloader.bin", 0x1000], ["scale-partitions.bin", 0x8000], ["scale-boot.bin", 0xe000], ["scale-app.bin", 0x10000]] },
  camera: { name: "Camera board", chip: "ESP32-S3", text: "ESP32-S3 N16R8 with OV5640. Use the USB port marked UART or COM.", baud: 460800, files: [["camera-bootloader.bin", 0x0], ["camera-partitions.bin", 0x8000], ["camera-app.bin", 0x10000], ["camera-start.bin", 0x810000]] },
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

// Opens the board's USB port and checks that it is the right one. `work(ask)` sends a line and waits for the matching answer.
async function talk(kind, work) {
  const port = await openPort();
  await port.open({ baudRate: 115200 }).catch(() => { throw Error("The port is in use. Close other programs that use the board, such as Arduino."); });
  let buffer = "";
  const reader = port.readable.getReader(), writer = port.writable.getWriter(), decoder = new TextDecoder();
  (async () => { try { for (;;) { const { value, done } = await reader.read(); if (done) break; buffer += decoder.decode(value, { stream: true }); } } catch { /* unplugged */ } })();
  const ask = async (line, pattern, seconds) => {
    buffer = "";
    await writer.write(new TextEncoder().encode(line + "\n"));
    for (let i = 0; i < seconds * 10; i++) { const m = buffer.match(pattern); if (m) return m; await wait(100); }
  };
  try {
    await port.setSignals({ dataTerminalReady: false, requestToSend: false });
    let found = null;
    for (let i = 0; i < 6 && !found; i++) found = await ask("FS?", /FS:HELLO:(scale|camera)/, 2);                              // it may still be starting
    if (!found) throw Error("The board did not answer. Is the firmware installed on it?");
    if (found[1] !== kind) throw Error(kind === "scale" ? "That is the camera board. Choose the scale board." : "That is the scale board. Choose the camera board.");
    return await work(ask);
  } finally { await reader.cancel().catch(() => {}); reader.releaseLock(); writer.releaseLock(); await port.close().catch(() => {}); }
}

// The Wi-Fi password goes over the cable only, never to the server.
export const pair = settings => talk("scale", async ask => {
  const m = await ask("FS:CONFIG:" + JSON.stringify(await settings()), /FS:(OK|ERROR):([^\r\n]*)[\r\n]/, 6);
  if (m?.[1] !== "OK") throw Error(m ? "The scale refused the settings: " + m[2] : "The scale did not confirm the settings");
});

// Both boards get the same random key, over the cable. It is made here, lives only in this page and is never shown or sent anywhere.
const linkBoard = (kind, key) => talk(kind, async ask => {
  if (!await ask("FS:LINK:" + key, /FS:LINKED/, 4)) throw Error("The board did not save the key. Install the latest firmware on it first.");
});

const GUIDE = "https://github.com/Abdullatif-kh/massvision#";
const step = (n, title, ...inside) => el("section", { class: "card step" }, el("b", { class: "num", "aria-hidden": "true" }, String(n)), el("div", { class: "stack" }, el("h2", {}, title), ...inside));

export function installPanel() {
  const cannot = !usable && el("p", { class: "note" }, "Installing from the browser needs Chrome or Edge on a computer. On this browser, download the files from the ", el("a", { href: "https://github.com/Abdullatif-kh/massvision/releases" }, "releases page"), " and follow the installation guide.");
  const intro = el("div", { class: "ink" }, el("h2", {}, "Add your scale"),
    el("p", {}, state.demo ? "The scale you see on this site is simulated, but this page is real: with your own boards plugged in, steps 1 and 2 work right here. Step 3 needs your own server, because that is where your sales are kept." : "Four steps, about ten minutes. Keep both boards and their USB cables next to this computer."),
    el("p", {}, "Nothing built yet? ", el("a", { href: GUIDE + "build-one-step-by-step" }, "The guide shows every part and every wire"), "."));

  // ---- 1. firmware
  const flasher = kind => {
    const board = BOARDS[kind], text = el("p", { class: "fine", role: "status" }), bar = el("i"), meter = el("span", { class: "bar thick", hidden: true }, bar);
    const say = (t, part) => { text.textContent = t; meter.hidden = false; bar.style.width = part * 100 + "%"; };
    const go = button("Install", async () => { try { await flash(kind, say); } catch (e) { text.textContent = e.message; throw e; } }, { kind: "main", wait: "Installing…" });
    go.disabled = !usable;
    return el("li", {}, el("b", {}, board.name), el("p", {}, board.text), el("div", { class: "line" }, go), meter, text);
  };

  // ---- 2. the encrypted link between the boards
  const key = [...crypto.getRandomValues(new Uint8Array(32))].map(b => b.toString(16).padStart(2, "0")).join(""), done = {}, linkText = el("p", { class: "fine", role: "status" });
  const linker = kind => {
    const b = button(BOARDS[kind].name, async () => {
      await linkBoard(kind, key); done[kind] = true; b.classList.add("done");
      linkText.textContent = done.scale && done.camera ? "Linked. From now on these two boards understand only each other." : kind === "camera" ? "The camera board has the key. Now give it to the scale board." : "The scale board has the key. Now give it to the camera board.";
    }, { wait: "Linking…" });
    b.disabled = !usable;
    return b;
  };

  // ---- 3. Wi-Fi and server
  const field = (label, more = {}) => { const input = el("input", { required: true, ...more }); return [el("label", {}, label, input), input]; };
  const [nameRow, name] = field("Name of the scale", { value: "Counter 1", maxLength: 40 }), [wifiRow, wifi] = field("Wi-Fi name (2.4 GHz)", { maxLength: 32 }), [passRow, pass] = field("Wi-Fi password", { type: "password", required: false, autocomplete: "off" }), [serverRow, server] = field("Server address", { value: location.origin + location.pathname.replace(/\/(index\.html)?$/, ""), dir: "ltr" });
  const go = el("button", { class: "btn main", disabled: !usable }, "Connect and pair");
  const slug = text => { const s = text.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, ""); return s.length >= 3 ? s.slice(0, 40) : "scale-" + (s || [...text].reduce((n, c) => (n * 31 + c.charCodeAt()) % 1e6, 0)); };
  const pairForm = state.demo
    ? el("div", { class: "stack" }, el("p", {}, "The scale needs a server to send its sales to. It runs on any laptop with Python and starts with one command. Then open this same page on it and go on with this step."),
      el("a", { class: "btn main", href: GUIDE + "step-6-start-the-server" }, "Start your own server"))
    : el("form", { class: "stack", onsubmit: async e => {
      e.preventDefault(); go.disabled = true; go.textContent = "Pairing…";
      try {
        const url = server.value.trim().replace(/\/$/, ""), id = slug(name.value);
        if (/\/\/(localhost|127\.)/.test(url)) throw Error("The scale cannot reach \u201clocalhost\u201d. Use this computer's address in your network, for example http://192.168.1.20:8000");
        await pair(async () => ({ ssid: wifi.value, password: pass.value, server: url, device_id: id, token: (await send("POST", "scales", { id, name: name.value.trim() })).token }));
        pass.value = ""; toast("Paired. The scale connects in a few seconds."); state.scale = id; await loadScales(); refresh();
      } catch (x) { toast(x.message, true); }
      go.disabled = false; go.textContent = "Connect and pair";
    } }, el("div", { class: "pairs" }, nameRow, serverRow, wifiRow, passRow), el("div", { class: "line" }, go), el("p", { class: "fine" }, "The Wi-Fi password goes to the scale over the cable. It is not sent to the server."));

  const list = el("div"), result = el("pre", { class: "out", hidden: true });
  const refresh = () => get("scales").then(all => list.replaceChildren(...(all.length ? all.map(s => { const row = scaleRow(s); if (!s.gateway && !state.demo) row.append(button("Remove", async () => { await send("DELETE", "scales/" + s.id); await loadScales(); refresh(); }, { kind: "quiet" })); return row; }) : [el("p", { class: "fine" }, "None yet. Your scale appears here after step 3.")]))).catch(() => {});
  refresh();
  return el("div", { class: "stack" }, cannot, intro,
    step(1, "Install the firmware", el("p", {}, "Plug one board into this computer with a USB data cable, press Install and choose the board in the list that opens. It takes about a minute and keeps an existing calibration and pairing. Later versions come over Wi-Fi."), el("ol", { class: "flash" }, flasher("scale"), flasher("camera"))),
    step(2, "Link the two boards", el("p", {}, "The boards talk by radio. This gives both the same secret key, so nobody nearby can read or fake their messages. Do both, one after the other."), el("div", { class: "line" }, linker("camera"), linker("scale")), linkText),
    step(3, "Connect the scale to Wi-Fi and the server", pairForm),
    step(4, "Calibrate, then sell", el("p", {}, "Put something of known weight on the scale once, so it learns what a gram is. After that, put a fruit on it: the sale appears on the Station page."), el("div", { class: "line" }, el("a", { class: "btn", href: "#developer/weight" }, "Open Weight"), el("a", { class: "btn", href: "#developer/camera" }, "Check the camera's view"))),
    el("div", { class: "two" }, card2("Connected devices", list), card2("Several scales in one shop?", el("p", {}, "A gateway is a small computer in the shop that runs this same server. The scales talk to it, and it sends the results on to the cloud. The shop goes on working when the internet is down."),
      el("div", { class: "line" }, button("Create a gateway token", async () => {
        if (state.demo) throw Error("Needs your own server");
        const { token } = await send("POST", "scales", { id: "gateway-" + Math.random().toString(36).slice(2, 6), name: "Shop gateway", type: "gateway" });
        result.hidden = false; result.textContent = `MASSVISION_UPSTREAM_URL=${server.value}\nMASSVISION_UPSTREAM_TOKEN=${token}`; refresh();
      })), result, el("p", { class: "fine" }, "Put these two lines in the .env file of the gateway. The token is shown only once."))));
}
const card2 = (title, ...inside) => el("div", { class: "card" }, el("h2", {}, title), ...inside);
