"""SQLite storage for the Pixel Trading Floor.

Stores headlines, price snapshots, risk alerts, morning briefs and desk logs.
Everything is timestamped in UTC (unix seconds) so the Analyst can read "the last 24 hours".
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import aiosqlite

SCHEMA = """
CREATE TABLE IF NOT EXISTS headlines (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    guid TEXT UNIQUE NOT NULL,
    title TEXT NOT NULL,
    link TEXT,
    source TEXT,
    published TEXT,
    tickers TEXT DEFAULT '[]',
    sentiment TEXT DEFAULT 'NEUTRAL',
    impact TEXT DEFAULT 'LOW',
    summary TEXT DEFAULT '',
    simulated INTEGER DEFAULT 0,
    ts REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS prices (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    symbol TEXT NOT NULL,
    price REAL NOT NULL,
    change_1h REAL,
    change_24h REAL,
    volume_24h REAL,
    source TEXT,
    ts REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_prices_symbol_ts ON prices(symbol, ts);
CREATE TABLE IF NOT EXISTS alerts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    symbol TEXT,
    trigger TEXT NOT NULL,
    move_pct REAL,
    severity TEXT NOT NULL,
    classification TEXT NOT NULL,
    reasoning TEXT NOT NULL,
    memo TEXT NOT NULL,
    ts REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS briefs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    content TEXT NOT NULL,
    model TEXT NOT NULL,
    ts REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS desk_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    desk TEXT NOT NULL,
    level TEXT NOT NULL,
    message TEXT NOT NULL,
    ts REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_logs_desk_ts ON desk_logs(desk, ts);
"""


class Database:
    def __init__(self, path: str | Path = "trading_floor.db") -> None:
        self.path = str(path)
        self.conn: aiosqlite.Connection | None = None

    async def connect(self) -> None:
        self.conn = await aiosqlite.connect(self.path)
        self.conn.row_factory = aiosqlite.Row
        await self.conn.execute("PRAGMA journal_mode=WAL")
        await self.conn.executescript(SCHEMA)
        await self.conn.commit()

    async def close(self) -> None:
        if self.conn:
            await self.conn.close()

    # ---------- helpers ----------
    async def _all(self, sql: str, args: tuple = ()) -> list[dict[str, Any]]:
        assert self.conn
        async with self.conn.execute(sql, args) as cur:
            rows = await cur.fetchall()
        return [dict(r) for r in rows]

    async def _exec(self, sql: str, args: tuple = ()) -> int:
        assert self.conn
        cur = await self.conn.execute(sql, args)
        await self.conn.commit()
        return cur.lastrowid or 0

    # ---------- headlines ----------
    async def headline_exists(self, guid: str) -> bool:
        rows = await self._all("SELECT 1 FROM headlines WHERE guid = ? LIMIT 1", (guid,))
        return bool(rows)

    async def insert_headline(self, h: dict[str, Any]) -> int:
        """Insert a processed headline. Returns its id, or 0 if it was a duplicate."""
        assert self.conn
        try:
            cur = await self.conn.execute(
                "INSERT INTO headlines (guid,title,link,source,published,tickers,sentiment,impact,summary,simulated,ts)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (
                    h["guid"], h["title"], h.get("link", ""), h.get("source", ""), h.get("published", ""),
                    json.dumps(h.get("tickers", [])), h.get("sentiment", "NEUTRAL"), h.get("impact", "LOW"),
                    h.get("summary", ""), int(h.get("simulated", False)), h.get("ts", time.time()),
                ),
            )
            await self.conn.commit()
            return cur.lastrowid or 0
        except aiosqlite.IntegrityError:
            return 0

    async def get_headline(self, hid: int) -> dict[str, Any] | None:
        rows = await self._all("SELECT * FROM headlines WHERE id = ?", (hid,))
        for r in rows:
            r["tickers"] = json.loads(r["tickers"] or "[]")
            r["simulated"] = bool(r["simulated"])
        return rows[0] if rows else None

    async def recent_headlines(self, hours: float = 24, limit: int = 50) -> list[dict[str, Any]]:
        rows = await self._all(
            "SELECT * FROM headlines WHERE ts >= ? ORDER BY ts DESC LIMIT ?",
            (time.time() - hours * 3600, limit),
        )
        for r in rows:
            r["tickers"] = json.loads(r["tickers"] or "[]")
            r["simulated"] = bool(r["simulated"])
        return rows

    # ---------- prices ----------
    async def insert_prices(self, quotes: list[dict[str, Any]], ts: float) -> None:
        assert self.conn
        await self.conn.executemany(
            "INSERT INTO prices (symbol,price,change_1h,change_24h,volume_24h,source,ts) VALUES (?,?,?,?,?,?,?)",
            [(q["symbol"], q["price"], q.get("change_1h"), q.get("change_24h"), q.get("volume_24h"), q.get("source"), ts)
             for q in quotes],
        )
        await self.conn.commit()

    async def price_summary(self, hours: float = 24) -> list[dict[str, Any]]:
        """First, last, high and low price per symbol over the window."""
        since = time.time() - hours * 3600
        return await self._all(
            """
            SELECT p.symbol,
                   (SELECT price FROM prices WHERE symbol=p.symbol AND ts>=? ORDER BY ts ASC LIMIT 1) AS first_price,
                   (SELECT price FROM prices WHERE symbol=p.symbol ORDER BY ts DESC LIMIT 1) AS last_price,
                   MAX(p.price) AS high, MIN(p.price) AS low,
                   (SELECT change_24h FROM prices WHERE symbol=p.symbol ORDER BY ts DESC LIMIT 1) AS change_24h,
                   (SELECT source FROM prices WHERE symbol=p.symbol ORDER BY ts DESC LIMIT 1) AS source
            FROM prices p WHERE p.ts >= ? GROUP BY p.symbol
            """,
            (since, since),
        )

    async def prune_prices(self, keep_hours: float = 48) -> None:
        await self._exec("DELETE FROM prices WHERE ts < ?", (time.time() - keep_hours * 3600,))

    # ---------- alerts ----------
    async def insert_alert(self, a: dict[str, Any]) -> int:
        return await self._exec(
            "INSERT INTO alerts (symbol,trigger,move_pct,severity,classification,reasoning,memo,ts) VALUES (?,?,?,?,?,?,?,?)",
            (a.get("symbol"), a["trigger"], a.get("move_pct"), a["severity"], a["classification"],
             a["reasoning"], a["memo"], a.get("ts", time.time())),
        )

    async def recent_alerts(self, hours: float = 24, limit: int = 30) -> list[dict[str, Any]]:
        return await self._all(
            "SELECT * FROM alerts WHERE ts >= ? ORDER BY ts DESC LIMIT ?", (time.time() - hours * 3600, limit)
        )

    # ---------- briefs ----------
    async def insert_brief(self, content: str, model: str) -> int:
        return await self._exec("INSERT INTO briefs (content,model,ts) VALUES (?,?,?)", (content, model, time.time()))

    async def latest_brief(self) -> dict[str, Any] | None:
        rows = await self._all("SELECT * FROM briefs ORDER BY ts DESC LIMIT 1")
        return rows[0] if rows else None

    # ---------- desk logs ----------
    async def insert_log(self, desk: str, level: str, message: str, ts: float) -> None:
        await self._exec("INSERT INTO desk_logs (desk,level,message,ts) VALUES (?,?,?,?)", (desk, level, message, ts))

    async def recent_logs(self, desk: str | None = None, hours: float = 24, limit: int = 200) -> list[dict[str, Any]]:
        if desk:
            return await self._all(
                "SELECT * FROM desk_logs WHERE desk=? AND ts>=? ORDER BY ts DESC LIMIT ?",
                (desk, time.time() - hours * 3600, limit),
            )
        return await self._all(
            "SELECT * FROM desk_logs WHERE ts>=? ORDER BY ts DESC LIMIT ?", (time.time() - hours * 3600, limit)
        )
