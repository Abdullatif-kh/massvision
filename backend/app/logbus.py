"""Live log bus.

Every part of the system (server, scale boards, camera boards, browser, gateway) writes one-line events here.
They are kept in memory for the Logs page and appended to data/logs/massvision.log (rotating, plain text) so a
person - or an assistant - can read exactly what happened. Secrets (Wi-Fi password, tokens) are never logged.
"""
from __future__ import annotations

import logging
import logging.handlers
import threading
import time
from collections import deque
from pathlib import Path

LEVELS = {"debug": 10, "info": 20, "warn": 30, "error": 40}
SOURCES = ("server", "scale", "camera", "app", "gateway")
_lock = threading.Lock()
_ring: deque = deque(maxlen=4000)
_seq = 0
_file = None
_last_error_seq = 0


def setup(data_dir: Path) -> Path:
    """(Re)open the log file under data_dir/logs. Safe to call more than once."""
    global _file
    folder = Path(data_dir) / "logs"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "massvision.log"
    logger = logging.getLogger("massvision")
    logger.setLevel(logging.INFO)
    logger.propagate = False
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        handler.close()
    handler = logging.handlers.RotatingFileHandler(path, maxBytes=1_000_000, backupCount=5, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(message)s"))
    logger.addHandler(handler)
    _file = logger
    return path


def add(src: str, level: str, msg: str) -> int:
    """Append one event; returns its sequence number."""
    global _seq, _last_error_seq
    level = level if level in LEVELS else "info"
    src = src if src in SOURCES else "server"
    msg = " ".join(str(msg).split())[:400]
    now = time.time()
    with _lock:
        _seq += 1
        seq = _seq
        _ring.append({"seq": seq, "t": round(now, 3), "src": src, "level": level, "msg": msg})
        if level == "error":
            _last_error_seq = seq
    if _file is not None:
        stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now)) + f".{int((now % 1) * 1000):03d}"
        try:
            _file.info(f"{stamp} [{src:<6}] {level.upper():<5} {msg}")
        except Exception:  # logging must never break the app
            pass
    return seq


def since(seq: int = 0, limit: int = 500, min_level: str = "info", src: str | None = None):
    floor = LEVELS.get(min_level, 20)
    with _lock:
        rows = [r for r in _ring if r["seq"] > seq and LEVELS[r["level"]] >= floor and (not src or r["src"] == src)]
        latest = _seq
        err = _last_error_seq
    if len(rows) > limit:
        rows = rows[-limit:]
    return {"entries": rows, "latest": latest, "last_error": err}


def clear():
    with _lock:
        _ring.clear()
