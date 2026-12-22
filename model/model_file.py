"""The .mvmodel file: a trained model with its names, ready for the camera board.

    0     "MVM1"              4   number of names (uint32)     8   length of the .tflite (uint32)     12  input size in pixels (uint32)
    16    SHA-256 of the .tflite (32 bytes)                    48  accuracy in thousandths (uint32)
    64    names, joined with commas, in the order of the model's outputs (UTF-8, up to 447 bytes)
    1024  the .tflite

The server checks it (backend/app/updates.py) and the camera board stores and reads it as it is (firmware/camera/main/main.cpp)."""
import hashlib
import re
import struct

HEADER, MOST = 1024, 2 * 1024 * 1024


def check_names(labels: list[str]):
    if not 2 <= len(labels) <= 24 or "other" not in labels or not all(re.fullmatch(r"[\w-]{1,40}", n) for n in labels) or len(",".join(labels).encode()) > 447:
        raise ValueError("A model needs 2 to 24 short names, one of them 'other'")


def pack(tflite: bytes, labels: list[str], size: int, accuracy: float) -> bytes:
    check_names(labels)
    if HEADER + len(tflite) > MOST:
        raise ValueError("The model is too large for the camera board")
    head = struct.pack("<4sIII32sI", b"MVM1", len(labels), len(tflite), size, hashlib.sha256(tflite).digest(), round(accuracy * 1000))
    return head.ljust(64, b"\0") + ",".join(labels).encode().ljust(HEADER - 64, b"\0") + tflite
