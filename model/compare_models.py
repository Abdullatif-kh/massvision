"""Compare two int8 models on exactly the same held-out photos (same split as train.py).

    python compare_models.py NAME=model.tflite [NAME=model.tflite ...] [--out report.json]   (any number of models; each uses its own input size)

Reports accuracy, per-item recall, how often the camera board would ACCEPT the answer (confidence >= 70 %), how often something that is
NOT a fruit (the 'other' photos: hands, keys, phone...) is wrongly accepted as a fruit, and accuracy at lower / higher light.
"""
import argparse, json, sys
from pathlib import Path
import numpy as np
from PIL import Image

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import train as T


def split():
    items = T.load_originals(); val = []
    for li in range(len(T.LABELS)):
        mine = sorted((it for it in items if it[1] == li), key=lambda it: it[2])
        for bi in range(0, len(mine), 4):
            if (bi // 4) % 5 == 4: val.extend(mine[bi:bi + 4])
    return val


def runner(path):
    import tensorflow as tf
    it = tf.lite.Interpreter(model_content=Path(path).read_bytes()); it.allocate_tensors()
    ind, outd = it.get_input_details()[0], it.get_output_details()[0]
    s_in, z_in = ind["quantization"]; s_out, z_out = outd["quantization"]; size = int(ind["shape"][1])
    def run(x):
        q = np.clip(np.round(x / s_in) + z_in, -128, 127).astype(np.int8)[None]
        it.set_tensor(ind["index"], q); it.invoke()
        lg = (it.get_tensor(outd["index"]).astype(np.float32) - z_out) * s_out
        e = np.exp(lg - lg.max()); return (e / e.sum())[0]
    run.size = size
    return run


def dim(im, k, noise):
    a = np.asarray(im).astype(np.float32) * k + np.random.default_rng(3).normal(0, noise, (im.size[1], im.size[0], 3))
    return Image.fromarray(np.clip(a, 0, 255).astype(np.uint8))


def evaluate(path, val, cx, cy, sz):
    run = runner(path); L = T.LABELS; oi = L.index("other"); n = len(val)
    S = run.size; P = [run(T.view(im, cx, cy, sz, S)) for im, _, _ in val]; y = np.array([li for _, li, _ in val])
    pred = np.array([int(p.argmax()) for p in P]); conf = np.array([float(p.max()) for p in P])
    r = {"photos": n, "accuracy": float((pred == y).mean()), "mean_confidence": float(conf.mean())}
    r["per_item_recall"] = {L[i]: round(float((pred[y == i] == i).mean()), 3) for i in range(len(L)) if (y == i).any()}
    r["accepted_at_70"] = float((conf >= .7).mean())
    fruit = y != oi
    r["fruit_found_and_accepted"] = float(((pred == y) & (conf >= .7))[fruit].mean())
    r["fruit_wrong_but_accepted"] = float(((pred != y) & (conf >= .7))[fruit].mean())
    r["not_fruit_accepted_as_fruit"] = float(((pred != oi) & (conf >= .7))[~fruit].mean()) if (~fruit).any() else None
    r["confidence_when_right"] = float(conf[pred == y].mean()); r["confidence_when_wrong"] = float(conf[pred != y].mean()) if (pred != y).any() else None
    ok = 0                                                                  # orientation test: the same photos turned 90 degrees (an item lying the other way)
    for (im, li, _) in val: ok += int(run(np.rot90(T.view(im, cx, cy, sz, S)).copy()).argmax() == li)
    r["turned_90_deg"] = ok / n
    for name, k, noise in (("light_x0.5", .5, 6), ("light_x0.35", .35, 8), ("light_x1.5", 1.5, 0)):
        ok = 0
        for (im, li, _) in val: ok += int(run(T.view(dim(im, k, noise), cx, cy, sz, S)).argmax() == li)
        r[name] = ok / n
    cm = np.zeros((len(L), len(L)), int)
    for yi, pi in zip(y, pred): cm[yi, pi] += 1
    r["confusion"] = cm.tolist()
    return r


if __name__ == "__main__":
    ap = argparse.ArgumentParser(); ap.add_argument("models", nargs="+"); ap.add_argument("--out", default=""); ap.add_argument("--subset", default="", help="only held-out photos whose file name starts with this (c_ = pictures taken live on the scale)")
    a = ap.parse_args(); cx, cy, sz = T.read_roi(); val = split()
    if a.subset: val = [v for v in val if v[2].startswith(a.subset)]
    print("picture area", (cx, cy, sz), "| held-out photos:", len(val))
    res = {}
    for spec in a.models:
        name, path = spec.split("=", 1); res[name] = evaluate(path, val, cx, cy, sz); res[name]["bytes"] = Path(path).stat().st_size
    names = list(res); keys = [k for k in res[names[-1]] if k not in ("confusion", "per_item_recall")]
    print(f"{'':32s}" + "".join(f"{n:>14s}" for n in names))
    for k in keys:
        def f(v):
            return "-" if v is None else (f"{v:.0f}" if k in ("photos", "bytes") else f"{v*100:.1f}%")
        print(f"{k:32s}" + "".join(f"{f(res[n][k]):>14s}" for n in names))
    for n in names:
        print(n, "recall:", res[n]["per_item_recall"]); print(n, "confusion (rows=truth)", T.LABELS); print(np.array(res[n]["confusion"]))
    if a.out: Path(a.out).write_text(json.dumps(res, indent=2), encoding="utf-8")