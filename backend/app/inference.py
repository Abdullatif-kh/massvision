"""Runs the camera's model on the computer.

It loads the SAME model.tflite that is flashed into the camera board and applies the SAME preprocessing as the camera
firmware (picture area, 180-degree turn, nearest-neighbour sampling, int8 quantisation, picture statistics), so a result
from the computer means exactly what a result from the camera means. The model itself is never modified.
"""
from __future__ import annotations

import io
import json
import threading
import time
from pathlib import Path

import numpy as np
from PIL import Image

try:
    from ai_edge_litert.interpreter import Interpreter
except Exception:          # the runtime is optional: without it the model simply stays on the camera board
    Interpreter = None


class LaptopModel:
    def __init__(self, model_path: Path, manifest_path: Path):
        self.model_path, self.manifest_path = Path(model_path), Path(manifest_path)
        self._lock = threading.Lock()
        self._it = None
        self._stamp = None
        self.labels: list[str] = []
        self.error: str | None = None

    def _load(self):
        stamp = (self.model_path.stat().st_mtime, self.manifest_path.stat().st_mtime)
        if self._it is not None and stamp == self._stamp:
            return
        if Interpreter is None:
            raise RuntimeError("ai_edge_litert is not installed")
        labels = json.loads(self.manifest_path.read_text(encoding="utf-8"))["labels"]
        it = Interpreter(model_content=self.model_path.read_bytes())
        it.allocate_tensors()
        self._it, self._stamp, self.labels = it, stamp, labels
        self.inp, self.out = it.get_input_details()[0], it.get_output_details()[0]

    def ready(self) -> bool:
        try:
            with self._lock:
                self._load()
            self.error = None
            return True
        except Exception as exc:
            self.error = str(exc)
            return False

    def classify(self, jpeg: bytes, roi: tuple[int, int, int]) -> dict:
        return self.classify_image(Image.open(io.BytesIO(jpeg)).convert("RGB"), roi)

    def classify_image(self, im: Image.Image, roi: tuple[int, int, int]) -> dict:
        started = time.perf_counter()
        w, h = im.size
        arr = np.asarray(im)
        with self._lock:
            self._load()
            th, tw = int(self.inp["shape"][1]), int(self.inp["shape"][2])
            cx, cy, sz = roi
            k = w / 640.0                                            # the area is given in 640x480 coordinates
            side = max(32, min(int(sz * k), min(w, h)))
            ox = max(0, min(int(cx * k) - side // 2, w - side))
            oy = max(0, min(int(cy * k) - side // 2, h - side))
            ys = oy + (side - 1 - (np.arange(th) * side) // th)      # rotated 180 degrees, nearest neighbour: exactly main.cpp
            xs = ox + (side - 1 - (np.arange(tw) * side) // tw)
            view = arr[ys][:, xs].astype(np.int32)                   # th x tw x 3
            scale, zero = self.inp["quantization"]
            q = np.clip(np.round(view / scale) + zero, -128, 127).astype(np.int8)
            lum = (view[..., 0] * 77 + view[..., 1] * 150 + view[..., 2] * 29) >> 8
            mean = float(lum.mean()); std = float(lum.std())
            grad = (np.abs(lum[:-1, 1:] - lum[:-1, :-1]) + np.abs(lum[1:, :-1] - lum[:-1, :-1])).sum()
            sharp = int(round(grad * 10.0 / ((tw - 1) * (th - 1))))
            self._it.set_tensor(self.inp["index"], q[None])
            self._it.invoke()
            raw = self._it.get_tensor(self.out["index"])[0].astype(np.float32)
            s_out, z_out = self.out["quantization"]
            logits = (raw - z_out) * s_out
            labels = list(self.labels)
        p = np.exp(logits - logits.max()); p /= p.sum()
        order = np.argsort(-p)[:3]
        top = [{"label": labels[int(i)], "conf": round(float(p[int(i)]), 4)} for i in order]
        return {"label": top[0]["label"], "conf": float(p[order[0]]), "margin": float(p[order[0]] - p[order[1]]), "top": top,
                "mean": int(round(mean)), "std": int(round(std)), "sharp": sharp, "size": [w, h],
                "ms": int(round((time.perf_counter() - started) * 1000))}
