"""Train the model on photos from the scale's own camera, and teach it new items.

Why: the general 36-class model never ranked a banana in its top 3 on this camera (cluttered mat, small item). Photos taken by this
camera, on this platform, in this light are what makes recognition reliable.

A new item: take its photos in the app (Developer > Model), download the ZIP and, with TensorFlow installed:

    python model/train.py --photos massvision-photos.zip      # our photos + yours -> model/out/massvision.mvmodel

Load that file in the app (Developer > Model) and send it to the scale. No firmware has to be built. Without --photos the model that comes
with MassVision is trained again from dataset/train/<item>/; --install then also puts it into the firmware sources.

Everything the camera does at run time is mirrored here: same picture area (ROI) from the app, same 180-degree rotation, same
nearest-neighbour sampling, the model input is raw 0..255 pixels (the model rescales inside) and its output is raw logits.
"""
from __future__ import annotations

import argparse, csv, hashlib, io, json, os, shutil, sys, time, zipfile
from pathlib import Path

import numpy as np
from PIL import Image, ImageEnhance, ImageFilter, ImageOps

from model_file import check_names, pack

HERE = Path(__file__).resolve().parent
APP = HERE.parent
LABELS = ["banana", "apple", "orange", "tomato", "cucumber", "other"]
PHOTOS = Path(os.environ.get("MASSVISION_PHOTOS", APP / "dataset" / "train"))      # one folder per item
CAMERA = "qvga"      # the camera now takes 320x240 pictures: older 640x480 photos are shrunk to that first so training sees what the camera sees
FW_CAM = APP / "firmware" / "camera" / "main"
FW_SCALE = APP / "firmware" / "massvision_scale"


ROI = 320, 240, 480                    # the picture area our own photos were taken with: centre x, centre y, size


def view(im: Image.Image, cx, cy, sz, size, rng=None):
    """What the camera firmware feeds the model: ROI crop, rotated 180 degrees, nearest-neighbour sampled to size x size."""
    if rng is not None:                                   # augmentation (training only)
        ang = rng.uniform(-180, 180) if rng.random() < .55 else rng.uniform(-12, 12)      # items lie at ANY angle (a cucumber standing upright must look like one lying across)
        im = im.rotate(ang, resample=Image.BILINEAR, center=(cx, cy), fillcolor=(36, 40, 30))
        k = rng.uniform(.30, .65) if rng.random() < .35 else rng.uniform(.65, 1.5)      # a third of the copies are dim (low light), the rest normal to bright
        im = ImageEnhance.Brightness(im).enhance(k)
        im = ImageEnhance.Contrast(im).enhance(rng.uniform(.8, 1.25))
        im = ImageEnhance.Color(im).enhance(rng.uniform(.85, 1.15))
        if rng.random() < .5:
            im = ImageOps.mirror(im); cx = 640 - cx
        if rng.random() < .25:
            im = im.filter(ImageFilter.GaussianBlur(rng.uniform(.4, 1.2)))
        sz = int(sz * rng.uniform(.85, 1.18)); cx += int(rng.integers(-26, 27)); cy += int(rng.integers(-26, 27))
    side = max(32, min(sz, 480))
    ox = int(np.clip(cx - side // 2, 0, 640 - side)); oy = int(np.clip(cy - side // 2, 0, 480 - side))
    crop = np.asarray(im.crop((ox, oy, ox + side, oy + side)).convert("RGB"))
    idx = (side - 1) - (np.arange(size) * side // size)    # rotated 180 degrees, nearest neighbour (exactly like main.cpp)
    out = crop[idx][:, idx].astype(np.float32)
    if rng is not None:
        out = np.clip(out + rng.normal(0, rng.uniform(0, 4) + max(0., .7 - k) * 14, out.shape), 0, 255)   # dim pictures are noisier on this sensor
        if rng.random() < .30:                                                         # random erasing: the model cannot rely on one tiny detail (memorising one particular item)
            eh, ew = int(rng.integers(size // 10, size // 4)), int(rng.integers(size // 10, size // 4))
            ey, ex = int(rng.integers(0, size - eh)), int(rng.integers(0, size - ew))
            out[ey:ey + eh, ex:ex + ew] = rng.uniform(20, 200, 3)
    return out


def as_camera(im: Image.Image) -> Image.Image:
    im = im.convert("RGB")
    if CAMERA == "qvga" and im.size[0] > 400:
        im = im.resize((320, 240), Image.BOX)                       # what the QVGA sensor mode gives
    if im.size != (640, 480):
        im = im.resize((640, 480), Image.NEAREST if im.size[0] <= 400 else Image.BICUBIC)   # firmware samples nearest-neighbour from the small picture
    return im


def load_originals():
    return [(as_camera(Image.open(f)), li, f.name, ROI) for li, lab in enumerate(LABELS) for f in sorted((PHOTOS / lab).glob("*.jpg"))]


def load_own(path):
    """The photos from the app: (label, situation, picture, picture area). Only the ones taken for teaching, whose names are certain."""
    found = []
    with zipfile.ZipFile(path) as z:
        for row in csv.DictReader(io.StringIO(z.read("labels.csv").decode("utf-8"))):
            if row["checked"] == "yes":
                area = tuple(int(v) for v in row["area"].split()) if row.get("area") else ROI
                found.append((row["label"], row["situation"] or "free", as_camera(Image.open(io.BytesIO(z.read(row["file"])))), area))
    return found


def split_own(items):
    """Every 5th photo of each situation is held out, so the score covers the bag, the low light and everything else."""
    train, val, seen = [], [], {}
    for it in items:
        key = it[1], it[2].split("_")[1]
        seen[key] = seen.get(key, 0) + 1
        (val if seen[key] % 5 == 0 else train).append(it)
    return train, val


def split(items):
    """Training and held-out photos. The published photos come with the list that was held out when the installed model was trained, so its
    accuracy can be measured again on photos it never saw. Other photos: they come in bursts of near-identical frames, so a random split
    would leak. Whole blocks of 4 consecutive photos are held out instead, every 5th block (about 20%)."""
    listed = PHOTOS.parent / "held_out.txt"
    if listed.exists():
        held = set(listed.read_text(encoding="utf-8").split())
        return [it for it in items if f"{LABELS[it[1]]}/{it[2]}" not in held], [it for it in items if f"{LABELS[it[1]]}/{it[2]}" in held]
    train, val = [], []
    for li in range(len(LABELS)):
        mine = sorted((it for it in items if it[1] == li), key=lambda it: it[2])
        for bi in range(0, len(mine), 4):
            (val if (bi // 4) % 5 == 4 else train).extend(mine[bi:bi + 4])
    return train, val


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")     # the project folder name is Arabic: never crash while printing
    except Exception:
        pass
    ap = argparse.ArgumentParser()
    ap.add_argument("--size", type=int, default=128)
    ap.add_argument("--aug", type=int, default=14, help="augmented copies per training photo")
    ap.add_argument("--epochs", type=int, default=14)
    ap.add_argument("--smooth", type=float, default=0.05, help="label smoothing: stops the model from saying 100% for everything (honest confidence)")
    ap.add_argument("--hard-factor", type=float, default=2.0, help="photos taken live on the scale (names starting with c_) get this many times more augmented copies: they are the real-life cases the model must get right")
    ap.add_argument("--boost", default="cucumber:1.6", help="more augmented copies for weak items, e.g. cucumber:1.6,banana:1.2")
    ap.add_argument("--photos", help="the ZIP from the app (Developer > Model)")
    ap.add_argument("--install", action="store_true")
    ap.add_argument("--min-photos", type=int, default=8)
    ap.add_argument("--out-dir", default=str(HERE / "out"))
    ap.add_argument("--camera", choices=["qvga", "vga"], default="qvga", help="resolution the camera uses at run time")
    ap.add_argument("--only", default="", help="train on a subset of items, e.g. banana,apple,orange,tomato,other (items not listed are simply not recognised)")
    ap.add_argument("--allow-partial", action="store_true", help="allow --install together with --only (the subset must include 'other')")
    args = ap.parse_args()
    global LABELS, CAMERA
    CAMERA = args.camera
    if args.only:
        if args.install and not (args.allow_partial and "other" in args.only.split(",")):
            sys.exit("--only with --install needs --allow-partial and the 'other' item in the list.")
        LABELS = [l for l in LABELS if l in args.only.split(",")]
    import tensorflow as tf
    tf.keras.utils.set_random_seed(7)
    rng = np.random.default_rng(7)
    own = load_own(args.photos) if args.photos else []
    if args.photos and not own:
        sys.exit("There are no photos in this ZIP that were taken with \"Take the photo\". See Developer > Model in the app.")
    if args.install and own:
        sys.exit("--install is for the model that comes with MassVision. Load model/out/massvision.mvmodel in the app instead.")
    new = sorted({label for label, *_ in own} - set(LABELS))
    LABELS = [l for l in LABELS if l != "other"] + new + ["other"]
    check_names(LABELS)
    items = load_originals()
    own = [(im, LABELS.index(label), f"own_{situation}_{i}", area) for i, (label, situation, im, area) in enumerate(own)]
    counts = {lab: sum(1 for it in items + own if it[1] == i) for i, lab in enumerate(LABELS)}
    print("photos:", counts, "| new:", ", ".join(new) or "nothing")
    low = [l for l, n in counts.items() if n < args.min_photos]
    if low:
        sys.exit(f"Need at least {args.min_photos} photos for: {', '.join(low)} (aim for 30 each). Take more under Developer > Model in the app.")
    S = args.size
    train, val = split(items)
    more, held = split_own(own)
    train += more; val += held
    xv = np.stack([view(im, *area, S) for im, _, _, area in val]); yv = np.array([it[1] for it in val])
    usual = max(1, sum(n for l, n in counts.items() if l not in new) / max(1, len(LABELS) - len(new)))
    boost = {k: float(v) for k, v in (b.split(":") for b in args.boost.split(",") if ":" in b)}
    xs, ys = [], []
    for im, li, name, area in train:
        fewer = min(3.0, usual / counts[LABELS[li]]) if LABELS[li] in new else 1.0            # a new item has fewer photos than ours: more copies of each
        xs.append(view(im, *area, S)); ys.append(li)
        for _ in range(int(args.aug * (args.hard_factor if name.startswith("c_") else 1) * boost.get(LABELS[li], 1.0) * fewer)):
            xs.append(view(im, *area, S, rng)); ys.append(li)
    xt = np.stack(xs); yt = np.array(ys)
    print(f"training views: {len(xt)} from {len(train)} photos | validation: {len(xv)} untouched photos")
    base = tf.keras.applications.MobileNetV2(input_shape=(S, S, 3), alpha=.35, include_top=False, weights="imagenet", pooling="avg")
    inp = tf.keras.Input((S, S, 3))                                   # raw pixels 0..255 (what the firmware sends)
    x = tf.keras.layers.Rescaling(1 / 127.5, offset=-1)(inp)
    x = base(x, training=False)
    x = tf.keras.layers.Dropout(.4)(x)                                  # stronger dropout + weight decay: less memorising of the training pieces
    out = tf.keras.layers.Dense(len(LABELS), kernel_regularizer=tf.keras.regularizers.l2(1e-3))(x)                        # raw logits: the firmware applies the softmax
    model = tf.keras.Model(inp, out)
    cw = {i: len(yt) / (len(LABELS) * max(1, (yt == i).sum())) for i in range(len(LABELS))}
    _ce = tf.keras.losses.CategoricalCrossentropy(from_logits=True, label_smoothing=args.smooth)
    def loss(y_true, logits):                                        # label smoothing: top score ends near 95 %, not a fake 100 %
        return _ce(tf.one_hot(tf.cast(tf.reshape(y_true, [-1]), tf.int32), len(LABELS)), logits)
    base.trainable = False
    model.compile(tf.keras.optimizers.Adam(1e-3), loss, metrics=["accuracy"])
    model.fit(xt, yt, validation_data=(xv, yv), epochs=args.epochs, batch_size=32, class_weight=cw, verbose=2)
    base.trainable = True
    for layer in base.layers[:-45]:
        layer.trainable = False
    model.compile(tf.keras.optimizers.Adam(1e-4), loss, metrics=["accuracy"])
    model.fit(xt, yt, validation_data=(xv, yv), epochs=args.epochs, batch_size=32, class_weight=cw, verbose=2)

    def softmax(z):
        e = np.exp(z - z.max(1, keepdims=True)); return e / e.sum(1, keepdims=True)
    pv = softmax(model.predict(xv, verbose=0)); pred = pv.argmax(1)
    acc = float((pred == yv).mean())
    print(f"\nKeras validation accuracy: {acc*100:.1f}%")

    def rep():
        for i in range(0, len(xt), max(1, len(xt) // 200)):
            yield [xt[i:i + 1].astype(np.float32)]
    conv = tf.lite.TFLiteConverter.from_keras_model(model)
    conv.optimizations = [tf.lite.Optimize.DEFAULT]
    conv.representative_dataset = rep
    conv.target_spec.supported_ops = [tf.lite.OpsSet.TFLITE_BUILTINS_INT8]
    conv.inference_input_type = tf.int8; conv.inference_output_type = tf.int8
    tfl = conv.convert()
    it = tf.lite.Interpreter(model_content=tfl); it.allocate_tensors()
    ind, outd = it.get_input_details()[0], it.get_output_details()[0]
    ops = sorted({d["op_name"] for d in it._get_ops_details()} - {"DELEGATE"})
    print("int8 model:", len(tfl), "bytes | input", ind["shape"], ind["quantization"], "| output", outd["shape"], outd["quantization"], "\nops:", ops)
    allowed = {"CONV_2D", "DEPTHWISE_CONV_2D", "FULLY_CONNECTED", "MAX_POOL_2D", "AVERAGE_POOL_2D", "MEAN", "RESHAPE", "SOFTMAX", "QUANTIZE",
               "DEQUANTIZE", "ADD", "MUL", "PAD", "RELU", "RELU6", "LOGISTIC", "SQUEEZE", "CONCATENATION"}
    bad = [o for o in ops if o not in allowed]
    if bad:
        sys.exit(f"The camera firmware does not include these operations yet: {bad}")
    s_in, z_in = ind["quantization"]; s_out, z_out = outd["quantization"]
    def int8_accuracy(views, truth):
        good = 0
        for xi, yi in zip(views, truth):
            q = np.clip(np.round(xi / s_in) + z_in, -128, 127).astype(np.int8)[None]
            it.set_tensor(ind["index"], q); it.invoke()
            good += int(((it.get_tensor(outd["index"]).astype(np.float32) - z_out) * s_out).argmax() == yi)
        return good / len(truth)
    def dim_photo(im, k, noise):
        a = np.asarray(im).astype(np.float32) * k + np.random.default_rng(3).normal(0, noise, (im.size[1], im.size[0], 3))
        return Image.fromarray(np.clip(a, 0, 255).astype(np.uint8))
    dark = {}
    for name, k, noise in (("light x0.5", .5, 6), ("light x0.35", .35, 8), ("light x1.5", 1.5, 0)):
        dark[name] = int8_accuracy([view(dim_photo(im, k, noise), *area, S) for im, _, _, area in val], yv)
        print(f"int8 accuracy on the held-out photos at {name}: {dark[name]*100:.1f}%")
    ok = 0; confs = []; wrong = []
    for xi, yi in zip(xv, yv):
        q = np.clip(np.round(xi / s_in) + z_in, -128, 127).astype(np.int8)[None]
        it.set_tensor(ind["index"], q); it.invoke()
        lg = (it.get_tensor(outd["index"]).astype(np.float32) - z_out) * s_out
        p = softmax(lg)[0]; ok += int(p.argmax() == yi); confs.append(float(p.max()))
        if p.argmax() != yi: wrong.append((LABELS[yi], LABELS[int(p.argmax())], round(float(p.max()), 2)))
    tacc = ok / len(yv)
    print(f"int8 (what the ESP32 will run) validation accuracy: {tacc*100:.1f}% | mean confidence {np.mean(confs)*100:.0f}% | below 0.70: {sum(c < .7 for c in confs)} of {len(confs)}")
    print("mistakes (truth -> guess, confidence):", wrong or "none")
    cm = np.zeros((len(LABELS), len(LABELS)), int)
    for yi, pi in zip(yv, pred): cm[yi, pi] += 1
    print("confusion (rows = truth):", LABELS); print(cm)
    out_dir = Path(args.out_dir); out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "model.tflite").write_bytes(tfl)
    digest = hashlib.sha256(tfl).hexdigest()
    report = {"trained": time.strftime("%Y-%m-%d %H:%M:%S"), "labels": LABELS, "photos": counts, "size": S,
              "keras_val_accuracy": acc, "int8_val_accuracy": tacc, "int8_lighting_robustness": dark, "camera": CAMERA, "confusion": cm.tolist(), "model_sha256": digest, "bytes": len(tfl), "mistakes": wrong}
    (out_dir / "report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    (out_dir / "massvision.mvmodel").write_bytes(pack(tfl, LABELS, S, tacc))
    for i in [LABELS.index(l) for l in new]:
        mine = [int(p == t) for p, t in zip(pred, yv) if t == i]
        print(f"{LABELS[i]}: {sum(mine)} of {len(mine)} photos it had not seen were right" if mine else f"{LABELS[i]}: too few photos to measure (5 per situation are needed)")
    print(f"\nDone: {out_dir / 'massvision.mvmodel'}\nLoad it in the app: Developer > Model, step 4.")
    if not args.install:
        return
    stamp = HERE / "backups" / time.strftime("%Y%m%d_%H%M%S"); stamp.mkdir(parents=True, exist_ok=True)       # whatever is installed now is kept before it is replaced
    for f in ("model.tflite", "model_manifest.json", "model_manifest.h", "classes.h"):
        if (FW_CAM / f).exists(): shutil.copy2(FW_CAM / f, stamp / f)
    if (FW_SCALE / "model_classes.h").exists(): shutil.copy2(FW_SCALE / "model_classes.h", stamp / "model_classes.h")
    print("previous model saved in", stamp.relative_to(HERE))
    shutil.copy2(out_dir / "model.tflite", FW_CAM / "model.tflite")
    manifest = {"model_sha256": digest, "source": "trained on the owner's own photos (model/train.py)", "labels": LABELS, "bytes": len(tfl),
                "input_shape": [1, S, S, 3], "output_shape": [1, len(LABELS)], "input_quantization": [float(s_in), int(z_in)],
                "output_quantization": [float(s_out), int(z_out)], "int8_validation_accuracy": tacc}
    (FW_CAM / "model_manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    (FW_CAM / "model_manifest.h").write_text(f'#pragma once\n#define FRESHSCALE_MODEL_SHA256 "{digest}"\n', encoding="utf-8")
    names = ",".join(f'"{l}"' for l in LABELS)
    (FW_CAM / "classes.h").write_text(f"#pragma once\nstatic const char *kClasses[]={{{names}}};\nstatic const int kClassCount={len(LABELS)};\n", encoding="utf-8")
    (FW_SCALE / "model_classes.h").write_text('// Generated by model/train.py. Keep in sync with the camera firmware.\n#pragma once\n'
                                              f'#define MODEL_SHA256 "{digest}"\nstatic const char* const kNames[] = {{{names}}};\n#define NCLS ((int)(sizeof(kNames) / sizeof(kNames[0])))\n', encoding="utf-8")
    print("Installed into the firmware sources. Now run python tools/export_web_model.py for the online demo, then build both boards (docs/install.md, From source).")


if __name__ == "__main__":
    main()
