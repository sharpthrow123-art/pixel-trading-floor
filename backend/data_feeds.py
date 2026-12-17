"""Free, no-auth market data: crypto prices and RSS headlines.

Prices: CoinGecko first, Binance public API second, and a clearly-labelled random-walk
simulation last (so the floor still animates when you're offline).
Headlines: public RSS feeds parsed with feedparser.

All the maths here is deterministic Python: the agents only *interpret* what this file detects.
"""
from __future__ import annotations

import asyncio
import hashlib
import math
import random
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any

import feedparser
import httpx

USER_AGENT = "PixelTradingFloor/1.0 (+https://github.com/)"

# symbol, CoinGecko id, Binance pair, round-number "level" step, simulation start price
COINS: list[tuple[str, str, str, float, float]] = [
    ("BTC", "bitcoin", "BTCUSDT", 1000.0, 97000.0),
    ("ETH", "ethereum", "ETHUSDT", 50.0, 3400.0),
    ("SOL", "solana", "SOLUSDT", 5.0, 190.0),
    ("BNB", "binancecoin", "BNBUSDT", 10.0, 650.0),
    ("XRP", "ripple", "XRPUSDT", 0.05, 2.2),
    ("DOGE", "dogecoin", "DOGEUSDT", 0.005, 0.32),
]
SYMBOLS = [c[0] for c in COINS]

RSS_FEEDS: list[tuple[str, str]] = [
    ("CoinDesk", "https://www.coindesk.com/arc/outboundfeeds/rss/"),
    ("Cointelegraph", "https://cointelegraph.com/rss"),
    ("Decrypt", "https://decrypt.co/feed"),
    ("CNBC Markets", "https://www.cnbc.com/id/10000664/device/rss/rss.html"),
]


def fmt_price(p: float) -> str:
    """Human price formatting: 97,120 / 3,401.25 / 0.3215."""
    if p >= 1000:
        return f"{p:,.0f}"
    if p >= 1:
        return f"{p:,.2f}"
    return f"{p:.4f}"


@dataclass
class MarketEvent:
    kind: str  # MOVE | LEVEL_BREAK | VOLUME_SPIKE
    symbol: str
    detail: str
    move_pct: float = 0.0
    data: dict[str, Any] = field(default_factory=dict)


class PriceFeed:
    """Polls prices, keeps a rolling history and detects market events."""

    def __init__(self, client: httpx.AsyncClient, move_threshold_pct: float = 2.5, move_window_min: float = 15) -> None:
        self.client = client
        self.move_threshold_pct = move_threshold_pct
        self.move_window_min = move_window_min
        self.history: dict[str, deque[tuple[float, float]]] = {s: deque(maxlen=2000) for s in SYMBOLS}
        self.last: dict[str, dict[str, Any]] = {}
        self.prev_volume: dict[str, float] = {}
        self.source = "starting"
        self.shock: dict[str, float] = {s: 1.0 for s in SYMBOLS}  # multiplicative offset from Simulate Shock
        self._sim = {c[0]: c[4] for c in COINS}
        self._sim_vol = {c[0]: c[4] * 4e5 for c in COINS}
        self.consecutive_failures = 0

    # ---------- fetching ----------
    async def _coingecko(self) -> list[dict[str, Any]]:
        ids = ",".join(c[1] for c in COINS)
        r = await self.client.get(
            "https://api.coingecko.com/api/v3/coins/markets",
            params={"vs_currency": "usd", "ids": ids, "price_change_percentage": "1h,24h"},
        )
        r.raise_for_status()
        by_id = {row["id"]: row for row in r.json()}
        out = []
        for sym, cg, *_ in COINS:
            row = by_id.get(cg)
            if not row or row.get("current_price") is None:
                continue
            out.append({
                "symbol": sym,
                "price": float(row["current_price"]),
                "change_1h": row.get("price_change_percentage_1h_in_currency"),
                "change_24h": row.get("price_change_percentage_24h_in_currency"),
                "volume_24h": row.get("total_volume"),
                "source": "coingecko",
            })
        if not out:
            raise RuntimeError("CoinGecko returned no rows")
        return out

    async def _binance(self) -> list[dict[str, Any]]:
        pairs = "[" + ",".join(f'"{c[2]}"' for c in COINS) + "]"
        r = await self.client.get("https://api.binance.com/api/v3/ticker/24hr", params={"symbols": pairs})
        r.raise_for_status()
        by_pair = {row["symbol"]: row for row in r.json()}
        out = []
        for sym, _, pair, *_ in COINS:
            row = by_pair.get(pair)
            if not row:
                continue
            out.append({
                "symbol": sym,
                "price": float(row["lastPrice"]),
                "change_1h": None,  # filled from our own history
                "change_24h": float(row["priceChangePercent"]),
                "volume_24h": float(row["quoteVolume"]),
                "source": "binance",
            })
        if not out:
            raise RuntimeError("Binance returned no rows")
        return out

    def _simulate(self) -> list[dict[str, Any]]:
        out = []
        for sym, *_ , start in COINS:
            vol = 0.0012 if sym in ("BTC", "ETH") else 0.0018
            self._sim[sym] *= math.exp(random.gauss(0, vol))
            self._sim_vol[sym] *= math.exp(random.gauss(0, 0.004))
            out.append({
                "symbol": sym,
                "price": self._sim[sym],
                "change_1h": None,
                "change_24h": (self._sim[sym] / start - 1) * 100,
                "volume_24h": self._sim_vol[sym],
                "source": "simulated",
            })
        return out

    async def fetch(self) -> list[dict[str, Any]]:
        quotes: list[dict[str, Any]] | None = None
        for fn in (self._coingecko, self._binance):
            try:
                quotes = await fn()
                self.consecutive_failures = 0
                break
            except Exception:  # noqa: BLE001 - any network/API failure falls through to the next source
                continue
        if quotes is None:
            self.consecutive_failures += 1
            if self.source not in ("simulated", "starting") and self.last:
                # keep the simulation continuous from the last real price
                for s, q in self.last.items():
                    self._sim[s] = q["raw_price"]
            quotes = self._simulate()

        now = time.time()
        self.source = quotes[0]["source"]
        for q in quotes:
            s = q["symbol"]
            # shocks decay back towards normal (~3% of the gap per poll)
            self.shock[s] = 1 + (self.shock[s] - 1) * 0.97
            raw = q["price"]
            q["raw_price"] = raw
            q["price"] = raw * self.shock[s]
            prev = self.last.get(s, {}).get("price")
            q["tick"] = 0 if prev is None else (1 if q["price"] > prev else -1 if q["price"] < prev else 0)
            self.history[s].append((now, q["price"]))
            # source-reported % changes don't know about a drill shock, so fold it in
            if q.get("change_24h") is not None:
                q["change_24h"] = ((1 + q["change_24h"] / 100) * self.shock[s] - 1) * 100
            if q.get("change_1h") is not None:
                q["change_1h"] = ((1 + q["change_1h"] / 100) * self.shock[s] - 1) * 100
            else:
                q["change_1h"] = self.change_over(s, 60)
            q["move_15m"] = self.change_over(s, self.move_window_min)
            q["shocked"] = abs(self.shock[s] - 1) > 0.001
        events = self._detect(quotes)
        self.last = {q["symbol"]: q for q in quotes}
        for q in quotes:
            self.prev_volume[q["symbol"]] = q.get("volume_24h") or 0
        self._events = events
        return quotes

    # ---------- deterministic maths ----------
    def change_over(self, symbol: str, minutes: float) -> float | None:
        h = self.history[symbol]
        if len(h) < 2:
            return None
        now_ts, now_p = h[-1]
        cutoff = now_ts - minutes * 60
        ref = h[0][1]
        for ts, p in h:
            if ts >= cutoff:
                ref = p
                break
        return (now_p / ref - 1) * 100 if ref else None

    def _detect(self, quotes: list[dict[str, Any]]) -> list[MarketEvent]:
        events: list[MarketEvent] = []
        steps = {c[0]: c[3] for c in COINS}
        for q in quotes:
            s, p = q["symbol"], q["price"]
            m = q.get("move_15m")
            if m is not None and abs(m) >= self.move_threshold_pct:
                events.append(MarketEvent("MOVE", s, f"{s} moved {m:+.2f}% in {self.move_window_min:.0f} min", m))
            prev = self.last.get(s)
            if prev:
                step = steps[s]
                a, b = math.floor(prev["price"] / step), math.floor(p / step)
                if a != b:
                    level = max(a, b) * step
                    direction = "above" if b > a else "below"
                    events.append(MarketEvent("LEVEL_BREAK", s, f"{s} broke {direction} {fmt_price(level)}",
                                              q.get("move_15m") or 0, {"level": level, "direction": direction}))
                pv, v = self.prev_volume.get(s) or 0, q.get("volume_24h") or 0
                if pv and v and (v / pv - 1) > 0.03:
                    events.append(MarketEvent("VOLUME_SPIKE", s,
                                              f"{s} 24h volume jumped {(v / pv - 1) * 100:.1f}% in one poll",
                                              q.get("move_15m") or 0, {"volume_24h": v}))
        return events

    def events(self) -> list[MarketEvent]:
        return getattr(self, "_events", [])

    def inject_shock(self, symbol: str, pct: float) -> None:
        """Simulate Market Shock: knock `pct` percent off a coin (e.g. -4.0)."""
        self.shock[symbol] *= 1 + pct / 100
        # make the 15-minute window see the drop immediately
        h = self.history[symbol]
        if h:
            ts, p = h[-1]
            h.append((ts + 0.001, p * (1 + pct / 100)))


class NewsFeed:
    """Fetches RSS headlines. Returns raw items; deduplication happens against SQLite."""

    def __init__(self, client: httpx.AsyncClient) -> None:
        self.client = client
        self.last_ok: list[str] = []
        self.last_failed: list[str] = []

    async def _one(self, name: str, url: str) -> list[dict[str, Any]]:
        r = await self.client.get(url, follow_redirects=True)
        r.raise_for_status()
        parsed = feedparser.parse(r.content)
        items = []
        for e in parsed.entries[:12]:
            title = (e.get("title") or "").strip()
            if not title:
                continue
            link = e.get("link") or ""
            guid = e.get("id") or link or hashlib.sha1(title.encode()).hexdigest()
            items.append({
                "guid": f"{name}:{guid}",
                "title": title,
                "link": link if link.startswith("http") else "",
                "source": name,
                "published": e.get("published") or e.get("updated") or "",
            })
        return items

    async def fetch(self) -> list[dict[str, Any]]:
        results = await asyncio.gather(*(self._one(n, u) for n, u in RSS_FEEDS), return_exceptions=True)
        items: list[dict[str, Any]] = []
        self.last_ok, self.last_failed = [], []
        for (name, _), res in zip(RSS_FEEDS, results):
            if isinstance(res, Exception):
                self.last_failed.append(name)
            else:
                self.last_ok.append(name)
                items.extend(res)
        # dedupe identical titles across sources
        seen, unique = set(), []
        for it in items:
            key = it["title"].lower()
            if key not in seen:
                seen.add(key)
                unique.append(it)
        return unique


def make_http_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=10.0, headers={"User-Agent": USER_AGENT})
