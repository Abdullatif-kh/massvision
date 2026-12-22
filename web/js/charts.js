// Three small charts, drawn as SVG or canvas on the dark panels. No library.
import { el, clamp } from "./core.js";

const NS = "http://www.w3.org/2000/svg";
function svg(tag, props, ...children) {
  const n = document.createElementNS(NS, tag);
  for (const [k, v] of Object.entries(props)) n.setAttribute(k, v);
  n.append(...children);
  return n;
}
const niceMax = v => { const p = 10 ** Math.floor(Math.log10(v)); return [1, 2, 4, 5, 10].find(k => k * p >= v) * p; };
const remember = new WeakMap();                                             // charts are redrawn when their box changes width
const resize = new ResizeObserver(list => list.forEach(e => { const c = remember.get(e.target); if (c && Math.abs(c.width - e.contentRect.width) > 4) c.draw(); }));
function responsive(box, draw) {
  const go = () => { const width = box.clientWidth; if (width) { remember.get(box).width = width; draw(width); } };
  remember.set(box, { width: 0, draw: go });
  resize.observe(box);
  go();
}

// rows: [{ name, tick, value }]
export function barChart(box, rows, describe, empty) {
  box.className = "plot";
  if (!rows.some(r => r.value)) { remember.delete(box); box.replaceChildren(el("p", { class: "none" }, empty)); return; }
  responsive(box, W => {
    const H = 270, L = 46, B = H - 30, T = 14, max = niceMax(Math.max(...rows.map(r => r.value))), y = v => B - (B - T) * v / max;
    const step = (W - L) / rows.length, bar = Math.min(44, step * .7), tip = el("div", { class: "tip", hidden: true });
    const root = svg("svg", { viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": "Revenue chart" });
    for (let i = 0; i <= 4; i++) {
      const v = max * i / 4, label = svg("text", { x: L - 10, y: y(v) + 5, "text-anchor": "end" });
      label.textContent = +v.toFixed(2);
      root.append(svg("line", { class: "grid", x1: L, x2: W, y1: y(v), y2: y(v) }), label);
    }
    let lastLabel = -99;
    rows.forEach((r, i) => {
      const x = L + step * (i + .5), top = r.value ? Math.min(y(r.value), B - 3) : B, k = Math.min(4, B - top);
      const g = svg("g", r.value ? { tabindex: 0, "aria-label": describe(r) } : {});
      if (r.value) g.append(svg("path", { class: "bar", d: `M${x - bar / 2} ${B}V${top + k}q0 ${-k} ${k} ${-k}h${bar - 2 * k}q${k} 0 ${k} ${k}V${B}z` }));
      g.append(svg("rect", { class: "hit", x: x - step / 2, y: T, width: step, height: B - T }));
      const show = on => { tip.hidden = !on; tip.textContent = describe(r); tip.style.left = clamp(x, 110, W - 110) + "px"; tip.style.top = top - 8 + "px"; };
      if (r.value) { g.onpointerenter = g.onfocus = () => show(true); g.onpointerleave = g.onblur = () => show(false); }
      root.append(g);
      if (r.tick && x - lastLabel > 78) { const t = svg("text", { x, y: H - 6, "text-anchor": "middle" }); t.textContent = r.tick; root.append(t); lastLabel = x; }
    });
    box.replaceChildren(root, tip);
  });
}

// series: [{ name, colour, values }], values share the same time axis; null = no reading
export function lineChart(box, series, { min, max, unit, limit, from }) {
  box.className = "plot";
  if (!series.some(s => s.values.filter(v => v != null).length > 1)) { remember.delete(box); box.replaceChildren(el("p", { class: "none" }, "No readings yet.")); return; }
  responsive(box, W => {
    const H = 220, L = 46, B = H - 28, T = 10, y = v => B - (B - T) * (clamp(v, min, max) - min) / (max - min);
    const root = svg("svg", { viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": series.map(s => s.name).join(" and ") + " temperature" });
    for (let v = min; v <= max; v += 20) {
      const t = svg("text", { x: L - 10, y: y(v) + 5, "text-anchor": "end" }); t.textContent = v + unit;
      root.append(svg("line", { class: "grid", x1: L, x2: W, y1: y(v), y2: y(v) }), t);
    }
    const cap = svg("text", { x: W, y: y(limit) + 20, "text-anchor": "end" }); cap.textContent = "Too hot";
    root.append(svg("line", { x1: L, x2: W, y1: y(limit), y2: y(limit), stroke: "#ff8a7d", "stroke-dasharray": "5 5" }));
    for (const s of series) {
      let pen = "M";
      const d = s.values.map((v, i) => { if (v == null) { pen = "M"; return ""; } const p = `${pen}${L + (W - L) * i / (s.values.length - 1)} ${y(v)}`; pen = "L"; return p; }).join("");
      root.append(svg("path", { d, fill: "none", stroke: s.colour, "stroke-width": 2.5, "stroke-linejoin": "round" }));
    }
    root.append(cap);
    const a = svg("text", { x: L, y: H - 4 }), b = svg("text", { x: W, y: H - 4, "text-anchor": "end" }); a.textContent = from; b.textContent = "now";
    root.append(a, b);
    box.replaceChildren(root, el("div", { class: "key" }, ...series.map(s => { const i = el("i"); i.style.background = s.colour; const v = s.values.filter(x => x != null).at(-1); return el("span", {}, i, `${s.name} ${v == null ? "–" : v.toFixed(0) + unit}`); })));
  });
}

// A plain running line for the live weight
export function sparkline(canvas, values) {
  const w = canvas.clientWidth, h = canvas.clientHeight, dpr = (devicePixelRatio || 1) * (canvas.currentCSSZoom || 1), pen = canvas.getContext("2d");
  if (!w) return;
  canvas.width = w * dpr; canvas.height = h * dpr;
  pen.scale(dpr, dpr);
  pen.strokeStyle = "#ffffff24"; pen.lineWidth = 1;
  for (let i = 0; i < 4; i++) { const y = 8.5 + Math.round((h - 17) * i / 3); pen.beginPath(); pen.moveTo(0, y); pen.lineTo(w, y); pen.stroke(); }
  if (values.length < 2) return;
  let lo = Math.min(...values), hi = Math.max(...values);
  if (hi - lo < 4) { lo -= 2; hi += 2; }
  pen.strokeStyle = "#d8ed28"; pen.lineWidth = 2.5; pen.lineJoin = "round"; pen.beginPath();
  values.forEach((v, i) => pen[i ? "lineTo" : "moveTo"](i / (values.length - 1) * w, h - 10 - (v - lo) / (hi - lo) * (h - 20)));
  pen.stroke();
}
