// Runs the camera board's INT8 model in the browser.
//
// web/demo/model.bin holds the same weights that are flashed on the ESP32-S3 (see scripts/export_web_model.py). The network is a
// MobileNetV2 (width 0.35, 128 x 128 input) and needs only six kinds of operation, so a small runner is enough: no ML library.
// Every value stays an 8-bit integer, as it does on the chip.

const clamp8 = v => v < -128 ? -128 : v > 127 ? 127 : v;
const SIZE = 128;

export async function loadModel(base = "demo/") {
  const [spec, bytes] = await Promise.all([
    fetch(base + "model.json").then(r => r.json()),
    fetch(base + "model.bin").then(r => r.arrayBuffer()),
  ]);
  return new Model(spec, bytes);
}

export class Model {
  constructor(spec, bytes) {
    this.spec = spec;
    this.labels = spec.labels;
    this.t = {};
    for (const [id, info] of Object.entries(spec.tensors)) {
      const kind = { int8: Int8Array, int32: Int32Array }[info.type];
      const size = info.shape.reduce((a, b) => a * b, 1);
      this.t[id] = { ...info, data: kind ? new kind(bytes, info.at, info.count) : new Int8Array(size) };
    }
  }

  // pixels: Uint8 RGB, 128 x 128 x 3. Returns the raw int8 scores, one per label.
  run(pixels) {
    const t = this.t, input = t[this.spec.input].data;
    for (let i = 0; i < input.length; i++) input[i] = pixels[i] - 128;
    for (const { op, in: ins, out } of this.spec.graph) OPS[op](ins.map(i => t[i]), t[out]);
    return t[this.spec.output].data;
  }

  // Same answer format as backend/app/inference.py
  classify(pixels) {
    const started = performance.now(), raw = this.run(pixels), out = this.t[this.spec.output];
    const logits = Array.from(raw, v => (v - out.zero) * out.scale), top = Math.max(...logits);
    const e = logits.map(v => Math.exp(v - top)), sum = e.reduce((a, b) => a + b, 0);
    const ranked = e.map((v, i) => ({ label: this.labels[i], conf: v / sum })).sort((a, b) => b.conf - a.conf);
    return { label: ranked[0].label, conf: ranked[0].conf, margin: ranked[0].conf - ranked[1].conf, top: ranked.slice(0, 3),
      ms: Math.round(performance.now() - started), ...stats(pixels) };
  }
}

// Brightness, contrast and sharpness, measured the way the firmware does: they explain why a photo failed.
function stats(p) {
  const lum = new Int32Array(SIZE * SIZE);
  let sum = 0, square = 0, edges = 0;
  for (let i = 0; i < lum.length; i++) {
    const v = lum[i] = (p[i * 3] * 77 + p[i * 3 + 1] * 150 + p[i * 3 + 2] * 29) >> 8;
    sum += v; square += v * v;
  }
  for (let y = 0; y < SIZE - 1; y++) for (let x = 0; x < SIZE - 1; x++) {
    const i = y * SIZE + x;
    edges += Math.abs(lum[i + 1] - lum[i]) + Math.abs(lum[i + SIZE] - lum[i]);
  }
  const mean = sum / lum.length;
  return { mean: Math.round(mean), std: Math.round(Math.sqrt(square / lum.length - mean * mean)),
    sharp: Math.round(edges * 10 / ((SIZE - 1) * (SIZE - 1))) };
}

// The model's view of a photo: the picture area, turned 180 degrees (the camera hangs upside down), nearest-neighbour sampled.
export function modelView(rgba, width, height, [cx, cy, size]) {
  const k = width / 640, side = Math.max(32, Math.min(Math.trunc(size * k), width, height));
  const ox = Math.max(0, Math.min(Math.trunc(cx * k) - (side >> 1), width - side));
  const oy = Math.max(0, Math.min(Math.trunc(cy * k) - (side >> 1), height - side));
  const out = new Uint8Array(SIZE * SIZE * 3);
  for (let y = 0, o = 0; y < SIZE; y++) {
    const sy = oy + side - 1 - Math.floor(y * side / SIZE);
    for (let x = 0; x < SIZE; x++) {
      const i = (sy * width + ox + side - 1 - Math.floor(x * side / SIZE)) * 4;
      out[o++] = rgba[i]; out[o++] = rgba[i + 1]; out[o++] = rgba[i + 2];
    }
  }
  return out;
}

// Fixed-point scaling exactly as TensorFlow Lite Micro does it on the chip: multiply by a 31-bit fraction and round, then divide by
// a power of two and round AGAIN. Rounding only once looks harmless but changes about one value in fifteen, and it adds up.
function quantise(real) {
  if (!real) return { mul: 0, down: 0 };
  let exp = Math.ceil(Math.log2(real)), frac = real / 2 ** exp;
  if (frac >= 1) { frac /= 2; exp++; }
  let fixed = Math.round(frac * 2147483648);
  if (fixed === 2147483648) { fixed /= 2; exp++; }
  return { mul: fixed / 2147483648 * 2 ** Math.max(0, exp), down: 2 ** Math.max(0, -exp) };
}
function scaled(value, { mul, down }) {
  const v = value * mul, first = v < 0 ? -Math.floor(0.5 - v) : Math.floor(v + 0.5);
  return down === 1 ? first : first < 0 ? -Math.floor(-first / down + 0.5) : Math.floor(first / down + 0.5);
}
const channelScales = (x, w, y, n) =>
  Array.from({ length: n }, (_, c) => quantise(x.scale * (w.scale[c] ?? w.scale) / y.scale));

// SAME padding, as TensorFlow defines it
function window(x, w, y) {
  const [, ih, iw] = x.shape, [, oh, ow] = y.shape, [, kh, kw] = w.shape;
  const sy = Math.round(ih / oh), sx = Math.round(iw / ow);
  return { ih, iw, oh, ow, kh, kw, sy, sx,
    py: Math.max(0, (oh - 1) * sy + kh - ih) >> 1, px: Math.max(0, (ow - 1) * sx + kw - iw) >> 1 };
}

const OPS = {
  CONV_2D([x, w, b], y) {
    const { ih, iw, oh, ow, kh, kw, sy, sx, py, px } = window(x, w, y);
    const ci = x.shape[3], co = y.shape[3], m = channelScales(x, w, y, co), X = x.data, W = w.data, B = b.data, Y = y.data, zx = x.zero;
    for (let r = 0, o = 0; r < oh; r++) for (let c = 0; c < ow; c++) for (let f = 0; f < co; f++, o++) {
      let acc = B[f];
      for (let i = 0; i < kh; i++) {
        const yy = r * sy - py + i;
        if (yy < 0 || yy >= ih) continue;
        for (let j = 0; j < kw; j++) {
          const xx = c * sx - px + j;
          if (xx < 0 || xx >= iw) continue;
          let a = (yy * iw + xx) * ci, k = ((f * kh + i) * kw + j) * ci;
          for (const end = a + ci; a < end; a++, k++) acc += (X[a] - zx) * W[k];
        }
      }
      Y[o] = clamp8(scaled(acc, m[f]) + y.zero);
    }
  },
  DEPTHWISE_CONV_2D([x, w, b], y) {
    const { ih, iw, oh, ow, kh, kw, sy, sx, py, px } = window(x, w, y);
    const ch = y.shape[3], m = channelScales(x, w, y, ch), X = x.data, W = w.data, B = b.data, Y = y.data, zx = x.zero;
    for (let r = 0, o = 0; r < oh; r++) for (let c = 0; c < ow; c++) for (let f = 0; f < ch; f++, o++) {
      let acc = B[f];
      for (let i = 0; i < kh; i++) {
        const yy = r * sy - py + i;
        if (yy < 0 || yy >= ih) continue;
        for (let j = 0; j < kw; j++) {
          const xx = c * sx - px + j;
          if (xx >= 0 && xx < iw) acc += (X[(yy * iw + xx) * ch + f] - zx) * W[(i * kw + j) * ch + f];
        }
      }
      Y[o] = clamp8(scaled(acc, m[f]) + y.zero);
    }
  },
  // In ADD and MUL, b is either as long as a or a single number
  ADD([a, b], y) {
    const big = 2 * Math.max(a.scale, b.scale), n = b.data.length, ONE = 1 << 20;      // sums are made with 20 extra bits
    const ka = quantise(a.scale / big), kb = quantise(b.scale / big), ky = quantise(big / (ONE * y.scale));
    for (let i = 0; i < y.data.length; i++)
      y.data[i] = clamp8(scaled(scaled((a.data[i] - a.zero) * ONE, ka) + scaled((b.data[i % n] - b.zero) * ONE, kb), ky) + y.zero);
  },
  MUL([a, b], y) {
    const k = quantise(a.scale * b.scale / y.scale), n = b.data.length;
    for (let i = 0; i < y.data.length; i++) y.data[i] = clamp8(scaled((a.data[i] - a.zero) * (b.data[i % n] - b.zero), k) + y.zero);
  },
  MEAN([x], y) {                                               // average over height and width
    const ch = x.shape[3], n = x.shape[1] * x.shape[2], k = quantise(x.scale / y.scale / n);
    for (let c = 0; c < ch; c++) {
      let s = 0;
      for (let i = c; i < x.data.length; i += ch) s += x.data[i];
      y.data[c] = clamp8(scaled(s - n * x.zero, k) + y.zero);
    }
  },
  FULLY_CONNECTED([x, w, b], y) {
    const [no, ni] = w.shape, m = channelScales(x, w, y, no);
    for (let o = 0; o < no; o++) {
      let acc = b.data[o];
      for (let i = 0; i < ni; i++) acc += (x.data[i] - x.zero) * w.data[o * ni + i];
      y.data[o] = clamp8(scaled(acc, m[o]) + y.zero);
    }
  },
};
