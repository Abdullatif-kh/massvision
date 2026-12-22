"""Settings from the environment. Every one has a default, so `uvicorn app.main:app` works on a laptop as it is."""
from __future__ import annotations

import json
import os
from pathlib import Path

VERSION = "2.1.0"                          # set by tools/version.py
ROOT = Path(__file__).resolve().parents[2]
WEB_DIR = ROOT / "web"
DATA_DIR = Path(os.getenv("MASSVISION_DATA_DIR", ROOT / "data"))            # SQLite file and logs; never committed
DATABASE_URL = os.getenv("DATABASE_URL", "")                                 # postgres://…  empty = SQLite in DATA_DIR
SETUP_CODE = os.getenv("MASSVISION_SETUP_CODE", "")                          # needed to create the owner on a public server

# Gateway mode: this server sits in the shop, serves its scales, and passes sales on to a cloud server.
UPSTREAM_URL = os.getenv("MASSVISION_UPSTREAM_URL", "").rstrip("/")
UPSTREAM_TOKEN = os.getenv("MASSVISION_UPSTREAM_TOKEN", "")
UPSTREAM_SECONDS = float(os.getenv("MASSVISION_UPSTREAM_SECONDS", "10"))

_manifest = json.loads((ROOT / "firmware" / "camera" / "main" / "model_manifest.json").read_text(encoding="utf-8"))
MODEL_SHA256 = os.getenv("MASSVISION_MODEL_SHA256", _manifest["model_sha256"]).lower()   # results of any other model are refused
LABELS = [label.lower() for label in _manifest["labels"]]                    # banana, apple, orange, tomato, cucumber, other
START_PRICES = {"apple": "9.00", "banana": "7.00", "cucumber": "5.00", "orange": "8.00", "tomato": "6.00"}      # SAR per kg
