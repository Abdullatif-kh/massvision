// Draws what the scale's own 128 x 160 screen shows. This is the drawing code of the firmware (massvision_scale.ino, "display")
// moved to a canvas, with the same font and the same pictures, so the page and the real screen look alike pixel for pixel.

const LIME = "#dbed29", GRAY = "#949e8c", YELLOW = "#ffbe29", RED = "#ff6563", DARK = "#212421", WHITE = "#fff", BLACK = "#000";
const W = 128, H = 160;
let sheet, places, font;

export const ready = (async () => {
  const info = await (await fetch(new URL("../assets/tft.json", import.meta.url))).json();
  places = info.places;
  font = info.font.match(/../g).map(h => parseInt(h, 16));
  sheet = new Image();
  sheet.src = new URL("../assets/tft.png", import.meta.url);
  await sheet.decode();
})();

export function makeScreen(canvas) {
  canvas.width = W; canvas.height = H;
  const c = canvas.getContext("2d");
  let last = "";

  const rect = (x, y, w, h, colour) => { c.fillStyle = colour; c.fillRect(x, y, w, h); };
  const picture = (name, x, y) => { const [sx, sy, w, h] = places[name]; c.drawImage(sheet, sx, sy, w, h, x, y, w, h); };
  function text(x, y, size, colour, s, back = BLACK) {
    for (const ch of String(s)) {
      const code = ch.charCodeAt(0) - 32;
      rect(x, y, 6 * size, 8 * size, back);
      if (code >= 0 && code < 95) for (let col = 0; col < 5; col++) for (let row = 0; row < 8; row++)
        if (font[code * 5 + col] >> row & 1) rect(x + col * size, y + row * size, size, size, colour);
      x += 6 * size;
    }
  }
  const middle = (y, size, colour, s) => text(Math.max(0, Math.trunc((W - s.length * 6 * size) / 2)), y, size, colour, s);
  const small = name => name.length <= 10 ? name : name.includes(" ") && name.indexOf(" ") <= 10 ? name.split(" ")[0] : name.slice(0, 9) + ".";
  function mark(cx, y, w, colour) {
    const h = Math.round(.225 * w), gap = Math.round(.092 * w);
    [[1, .8], [.72, .52], [.44, .24]].forEach(([top, bottom], i) => {
      for (let r = 0; r < h; r++) { const half = Math.trunc((top + (bottom - top) * r / (h - 1)) * w / 2); rect(cx - half, y + i * (h + gap) + r, half * 2 + 1, 1, colour); }
    });
  }
  function icon(id, y) {
    const x = (W - 56) / 2;
    if (places[id]) return picture(id, x, y);
    c.fillStyle = LIME; c.beginPath(); c.arc(W / 2, y + 28, 26, 0, 7); c.fill();
    text(W / 2 - 12, y + 14, 4, BLACK, (id[0] || "?").toUpperCase(), LIME);
  }
  const kg = grams => (Math.max(0, grams) / 1000).toFixed(3);

  const screens = {
    splash: () => picture("SPLASH", 0, 0),
    setup() { mark(64, 28, 46, LIME); picture("WM_BIG", 12, 70); middle(96, 1, WHITE, "Not paired yet."); middle(110, 1, GRAY, "Open the app:"); middle(122, 1, GRAY, "Developer > Install"); },
    calibrate() { icon("scale", 16); middle(80, 2, LIME, "Calibrate"); middle(102, 1, WHITE, "Use the app:"); middle(114, 1, WHITE, "Developer > Weight,"); middle(126, 1, WHITE, "then a known weight."); },
    place() { icon("scale", 36); middle(102, 2, WHITE, "Place item"); middle(122, 1, GRAY, "on the scale"); },
    weighing(s) { mark(64, 14, 40, LIME); picture("WM_BIG", 12, 52); middle(80, 1, LIME, "Weighing..."); text(4, 92, 4, WHITE, kg(s.grams)); middle(126, 2, GRAY, "kg"); middle(148, 1, GRAY, "Hold still"); },
    checking(s) {
      icon("camera", 18); middle(80, 2, LIME, "Checking"); middle(102, 2, WHITE, kg(s.grams) + " kg");
      if (s.tries > 1) middle(128, 1, GRAY, `try ${s.tries} of 2`);
      if (!s.camera) middle(146, 1, RED, "Camera link down");
    },
    result(s) {
      icon(s.id, 15); middle(75, 2, WHITE, small(s.name)); middle(95, 1, GRAY, `${kg(s.grams)} kg  ${s.price}/kg`);
      text(4, 108, 1, GRAY, "TOTAL (SAR)"); text(4, 118, 3, LIME, s.total);
      const percent = Math.round((s.confidence || 0) * 100);
      if (s.offline) middle(147, 1, GRAY, `Match ${percent}% offline`);
      else if (s.manual) middle(147, 1, GRAY, "Chosen by seller");
      else {
        text(4, 147, 1, GRAY, `Match ${percent}%`);
        rect(64, 146, 60, 9, GRAY); rect(65, 147, 58, 7, BLACK);
        rect(65, 147, Math.trunc(58 * percent / 100), 7, percent >= 85 ? LIME : percent >= 70 ? YELLOW : RED);
      }
    },
    unsure(s) { icon("question", 16); middle(78, 2, WHITE, "Not sure"); if (s.reason) middle(100, 1, LIME, s.reason); middle(116, 1, GRAY, "Lift the item and"); middle(128, 1, GRAY, "place it again."); },
    teach() { icon("camera", 22); middle(84, 2, LIME, "Teaching"); middle(106, 1, WHITE, "Taking photos for"); middle(118, 1, WHITE, "the camera model."); middle(136, 1, GRAY, "Price paused briefly"); },
    off() {},
  };

  // s: { mode, wifi, server, camera, ... } - see `screens`
  return function show(s) {
    const key = JSON.stringify(s);
    if (key === last || !font) return;
    last = key;
    rect(0, 0, W, H, BLACK);
    screens[s.mode](s);
    if (s.mode === "splash" || s.mode === "off") return;
    rect(0, 0, W, 12, DARK); mark(9, 2, 11, LIME); picture("WM_TOP", 19, 1);
    text(W - 46, 2, 1, s.wifi ? LIME : RED, "W", DARK); text(W - 34, 2, 1, s.server ? LIME : RED, "SV", DARK); text(W - 14, 2, 1, s.camera ? LIME : RED, "C", DARK);
  };
}

// For a real scale: its screen can be worked out from what the server knows.
export function screenOf(station, hw) {
  const base = { wifi: station.online, server: station.online, camera: !!hw?.link, grams: station.weight_g, tries: hw?.tries || 1 };
  if (!station.online) return { ...base, mode: "off" };
  if (!station.calibrated) return { ...base, mode: "calibrate" };
  const p = station.product;
  if (p) return { ...base, mode: "result", id: p.id, name: p.name, price: p.price_kg, total: p.total, confidence: p.confidence, manual: p.source === "manual" };
  if (!station.weight_g) return { ...base, mode: "place" };
  if (!station.stable) return { ...base, mode: "weighing" };
  return station.problem ? { ...base, mode: "unsure", reason: "" } : { ...base, mode: "checking" };
}
