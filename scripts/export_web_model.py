"""Convert the camera's model.tflite into the two small files the online demo loads (web/demo/model.json + model.bin).

Nothing is retrained or re-quantised: the int8 weights, int32 biases and quantisation numbers are copied as they are, so the
browser computes with exactly the numbers that are flashed on the ESP32-S3.

    pip install -r backend/requirements-laptop-model.txt
    python scripts/export_web_model.py
"""
import hashlib
import json
from pathlib import Path

import numpy as np
from ai_edge_litert.interpreter import Interpreter, OpResolverType

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "firmware" / "camera" / "main" / "model.tflite"
OUT = ROOT / "web" / "demo"
SUPPORTED = {"CONV_2D", "DEPTHWISE_CONV_2D", "ADD", "MUL", "MEAN", "FULLY_CONNECTED"}


def main():
    blob = SOURCE.read_bytes()
    net = Interpreter(model_content=blob, experimental_op_resolver_type=OpResolverType.BUILTIN_REF)
    net.allocate_tensors()
    tensors = {t["index"]: t for t in net.get_tensor_details()}
    ops = net._get_ops_details()
    produced = {int(i) for op in ops for i in op["outputs"]}
    entry = int(net.get_input_details()[0]["index"])

    data, offset, table = [], 0, {}

    def describe(index):
        nonlocal offset
        index = int(index)
        if index in table:
            return
        t = tensors[index]
        q = t["quantization_parameters"]
        item = {"shape": [int(v) for v in t["shape"]], "zero": int(q["zero_points"][0]) if len(q["zero_points"]) else 0}
        scales = [float(f"{v:.9g}") for v in q["scales"]]                 # 9 digits describe a 32-bit float exactly
        item["scale"] = scales if len(scales) > 1 else (scales[0] if scales else 0)
        if index not in produced and index != entry:                       # a constant: weights, biases
            values = net.get_tensor(index)
            raw = values.tobytes()
            pad = -offset % 4                                               # int32 arrays must start on a multiple of 4
            data.append(b"\0" * pad)
            offset += pad
            item.update(type=str(values.dtype), at=offset, count=int(values.size))
            data.append(raw)
            offset += len(raw)
            if values.dtype == np.int32:
                del item["scale"]                                           # a bias needs no scale: it is already in accumulator units
        table[index] = item

    graph = []
    for op in ops:
        name = op["op_name"]
        if name not in SUPPORTED:
            raise SystemExit(f"The browser runner does not know the operation {name}")
        inputs, output = [int(i) for i in op["inputs"] if i >= 0], int(op["outputs"][0])
        for i in (*inputs, output):
            describe(i)
        graph.append({"op": name, "in": inputs, "out": output})

    labels = json.loads((SOURCE.parent / "model_manifest.json").read_text(encoding="utf-8"))["labels"]
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "model.bin").write_bytes(b"".join(data))
    (OUT / "model.json").write_text(json.dumps({
        "sha256": hashlib.sha256(blob).hexdigest(), "labels": labels, "input": entry,
        "output": int(net.get_output_details()[0]["index"]), "tensors": table, "graph": graph}, separators=(",", ":")), encoding="utf-8")
    print(f"{len(graph)} operations, {offset / 1024:.0f} KB of weights")


if __name__ == "__main__":
    main()
