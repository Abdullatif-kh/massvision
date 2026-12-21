"""One small layer over SQLite (shop, gateway, tests) and Postgres (cloud). The SQL is written so that both accept it."""
from __future__ import annotations

import sqlite3
import time
from contextlib import contextmanager

from . import config

POSTGRES = config.DATABASE_URL.startswith(("postgres://", "postgresql://"))
_pool = None

SCHEMA = """
CREATE TABLE IF NOT EXISTS users(username TEXT PRIMARY KEY, password_hash TEXT NOT NULL, salt TEXT NOT NULL, role TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS sessions(digest TEXT PRIMARY KEY, username TEXT NOT NULL, expires DOUBLE PRECISION NOT NULL);
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS devices(id TEXT PRIMARY KEY, type TEXT NOT NULL, name TEXT NOT NULL, token_hash TEXT NOT NULL UNIQUE,
    last_seen DOUBLE PRECISION, config TEXT NOT NULL DEFAULT '{}', gateway TEXT);
CREATE TABLE IF NOT EXISTS products(id TEXT PRIMARY KEY, name TEXT NOT NULL, price_kg TEXT NOT NULL, was_kg TEXT,
    active INTEGER NOT NULL DEFAULT 1, version INTEGER NOT NULL DEFAULT 1, stock_g BIGINT, low_g BIGINT NOT NULL DEFAULT 2000);
CREATE TABLE IF NOT EXISTS sales(id TEXT PRIMARY KEY, product_id TEXT NOT NULL, product_name TEXT NOT NULL, weight_g INTEGER NOT NULL,
    price_kg TEXT NOT NULL, total TEXT NOT NULL, created DOUBLE PRECISION NOT NULL, source TEXT NOT NULL, scale_id TEXT, receipt_id TEXT);
CREATE INDEX IF NOT EXISTS sales_created ON sales(created);
CREATE TABLE IF NOT EXISTS receipts(id TEXT PRIMARY KEY, number INTEGER NOT NULL, created DOUBLE PRECISION NOT NULL, payment TEXT NOT NULL,
    total TEXT NOT NULL, scale_id TEXT, seller TEXT);
CREATE TABLE IF NOT EXISTS shots(id TEXT PRIMARY KEY, created DOUBLE PRECISION NOT NULL, scale_id TEXT, kind TEXT NOT NULL, ok INTEGER NOT NULL,
    weight_g INTEGER, label TEXT, confidence DOUBLE PRECISION, margin DOUBLE PRECISION, top TEXT, mean INTEGER, std INTEGER, sharp INTEGER,
    cam_ms INTEGER, infer_ms INTEGER, code TEXT, reason TEXT, hint TEXT);
CREATE TABLE IF NOT EXISTS photos(id TEXT PRIMARY KEY, created DOUBLE PRECISION NOT NULL, kind TEXT NOT NULL, label TEXT, weight_g INTEGER,
    jpeg BLOB NOT NULL);
CREATE TABLE IF NOT EXISTS telemetry(ts DOUBLE PRECISION NOT NULL, scale_id TEXT NOT NULL, bot_temp DOUBLE PRECISION, cam_temp DOUBLE PRECISION,
    rssi INTEGER, heap INTEGER);
CREATE INDEX IF NOT EXISTS telemetry_ts ON telemetry(ts);
CREATE TABLE IF NOT EXISTS outbox(sale_id TEXT PRIMARY KEY, change INTEGER NOT NULL)
"""


class _Postgres:
    """Makes a psycopg connection answer like sqlite3: `?` placeholders and rows that work as dicts."""
    def __init__(self, connection): self.connection = connection
    def execute(self, sql, args=()): return self.connection.execute(sql.replace("%", "%%").replace("?", "%s"), args)


def _postgres_pool():
    global _pool
    if _pool is None:
        from psycopg.rows import dict_row
        from psycopg_pool import ConnectionPool
        # prepare_threshold=None: works behind transaction poolers such as the ones of Supabase and Neon
        _pool = ConnectionPool(config.DATABASE_URL, min_size=1, max_size=8, open=True, check=ConnectionPool.check_connection,
                               kwargs={"row_factory": dict_row, "prepare_threshold": None})
    return _pool


@contextmanager
def db():
    """A transaction: committed at the end of the block, rolled back if it raises."""
    if POSTGRES:
        with _postgres_pool().connection() as connection:
            yield _Postgres(connection)
        return
    connection = sqlite3.connect(config.DATA_DIR / "massvision.sqlite3", timeout=8)
    connection.row_factory = sqlite3.Row
    try:
        yield connection
        connection.commit()
    except BaseException:
        connection.rollback()
        raise
    finally:
        connection.close()


def initialize():
    if not POSTGRES:
        config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    with db() as c:
        if not POSTGRES:
            c.execute("PRAGMA journal_mode=WAL")
        for statement in SCHEMA.split(";"):
            c.execute(statement.replace("BLOB", "BYTEA") if POSTGRES else statement)
        if c.execute("SELECT 1 FROM settings WHERE key='started'").fetchone() is None:
            for label, price in config.START_PRICES.items():
                c.execute("INSERT INTO products(id,name,price_kg) VALUES(?,?,?) ON CONFLICT DO NOTHING", (label, label.capitalize(), price))
            c.execute("INSERT INTO settings(key,value) VALUES('started',?)", (str(time.time()),))


def close():
    global _pool
    if _pool is not None:
        _pool.close()
        _pool = None


def rows(sql, args=()) -> list[dict]:
    with db() as c:
        return [dict(r) for r in c.execute(sql, args).fetchall()]


def one(sql, args=()) -> dict | None:
    with db() as c:
        row = c.execute(sql, args).fetchone()
    return dict(row) if row else None


def get_setting(key: str, default: str = "") -> str:
    row = one("SELECT value FROM settings WHERE key=?", (key,))
    return row["value"] if row else default


def put_setting(key: str, value: str):
    with db() as c:
        c.execute("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))
