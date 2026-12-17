"""Event-driven orchestrator: runs the loops, wakes desks, and broadcasts floor state.

Loops:
- price loop  (every PRICE_POLL_SECONDS): fetch prices -> store -> detect events -> Crypto Desk callouts,
                                           big moves wake the Risk Desk
- news loop   (every NEWS_POLL_SECONDS):  fetch RSS -> dedupe against SQLite -> News Desk tags a batch,
                                           HIGH impact wakes the Risk Desk
- risk worker (event-driven):             waits on a queue; only runs when woken
- brief scheduler (daily at BRIEF_HOUR):  Analyst Desk writes the Morning Brief (also on demand)
"""
from __future__ import annotations

import asyncio
import os
import random
import time
from collections import deque
from datetime import datetime, timedelta
from typing import Any, Awaitable, Callable
from zoneinfo import ZoneInfo

from agents import build_desks
from data_feeds import MarketEvent, NewsFeed, PriceFeed, make_http_client
from database import Database

Broadcast = Callable[[dict[str, Any]], Awaitable[None]]

PRICE_POLL = float(os.getenv("PRICE_POLL_SECONDS", "20"))
NEWS_POLL = float(os.getenv("NEWS_POLL_SECONDS", "60"))
MOVE_PCT = float(os.getenv("MOVE_THRESHOLD_PCT", "2.5"))
MOVE_WIN = float(os.getenv("MOVE_WINDOW_MINUTES", "15"))
BRIEF_HOUR = int(os.getenv("BRIEF_HOUR", "7"))
TZ = ZoneInfo(os.getenv("TIMEZONE", "Europe/Zurich"))
MAX_NEW_HEADLINES = 12
EVENT_COOLDOWN = {"MOVE": 600, "LEVEL_BREAK": 900, "VOLUME_SPIKE": 900}

SHOCK_HEADLINES = [
    "Major exchange pauses all withdrawals after suspected hot-wallet exploit",
    "Large stablecoin briefly loses its dollar peg as redemptions surge",
    "Regulator files emergency action against a top-five crypto exchange",
]


class Orchestrator:
    def __init__(self, db: Database, broadcast: Broadcast) -> None:
        self.db = db
        self.broadcast = broadcast
        self.http = make_http_client()
        self.prices = PriceFeed(self.http, MOVE_PCT, MOVE_WIN)
        self.news = NewsFeed(self.http)
        self.desks = build_desks(self.log)
        self.state: dict[str, dict[str, Any]] = {
            d: {"status": "idle", "bubble": None, "bubble_kind": None, "since": time.time()} for d in self.desks
        }
        self.logs: dict[str, deque[dict[str, Any]]] = {d: deque(maxlen=200) for d in self.desks}
        self.risk_queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self.paused = False
        self._resume = asyncio.Event()
        self._resume.set()
        self._tasks: list[asyncio.Task[Any]] = []
        self._cooldowns: dict[tuple[str, str], float] = {}
        self._seen_guids: set[str] = set()
        self._brief_lock = asyncio.Lock()
        self._first_news = True
        self.next_brief_at: datetime | None = None
        self.drills: list[dict[str, Any]] = []  # artificial shocks, so the Analyst can separate them from real moves

    # ------------------------------------------------------------------ lifecycle
    async def start(self) -> None:
        mode = "Claude" if self.desks["news"].ai_enabled else "RULES MODE (no ANTHROPIC_API_KEY)"
        await self.log("system", "info", f"Floor opening. Agents running on {mode}.")
        self._tasks = [
            asyncio.create_task(self._loop(self._price_tick, PRICE_POLL, "price")),
            asyncio.create_task(self._loop(self._news_tick, NEWS_POLL, "news", initial_delay=2)),
            asyncio.create_task(self._risk_worker()),
            asyncio.create_task(self._brief_scheduler()),
        ]

    async def stop(self) -> None:
        for t in self._tasks:
            t.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        await self.http.aclose()

    async def _loop(self, fn: Callable[[], Awaitable[None]], every: float, name: str, initial_delay: float = 0) -> None:
        await asyncio.sleep(initial_delay)
        while True:
            await self._resume.wait()
            started = time.monotonic()
            try:
                await fn()
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001 - a bad tick must never kill the floor
                await self.log("system", "error", f"{name} loop error: {type(e).__name__}: {e}")
            await asyncio.sleep(max(1.0, every - (time.monotonic() - started)))

    # ------------------------------------------------------------------ broadcasting helpers
    async def log(self, desk: str, level: str, message: str) -> None:
        entry = {"desk": desk, "level": level, "message": message, "ts": time.time()}
        if desk in self.logs:
            self.logs[desk].append(entry)
        try:
            await self.db.insert_log(desk, level, message, entry["ts"])
        except Exception:  # noqa: BLE001
            pass
        await self.broadcast({"type": "log", **entry})

    async def set_desk(self, desk: str, status: str, bubble: str | None = None, kind: str | None = None) -> None:
        self.state[desk] = {"status": status, "bubble": bubble, "bubble_kind": kind, "since": time.time()}
        await self.broadcast({"type": "desk", "desk": desk, **self.state[desk]})

    async def push_stats(self) -> None:
        await self.broadcast({"type": "stats", "desks": {d: x.stats.as_dict() for d, x in self.desks.items()}})

    async def _idle_later(self, desk: str, seconds: float, only_if: str | None = None) -> None:
        await asyncio.sleep(seconds)
        if only_if is None or self.state[desk]["status"] == only_if:
            await self.set_desk(desk, "idle")

    def _later(self, coro: Awaitable[None]) -> None:
        asyncio.create_task(coro)  # type: ignore[arg-type]

    # ------------------------------------------------------------------ price loop
    async def _price_tick(self) -> None:
        quotes = await self.prices.fetch()
        ts = time.time()
        await self.db.insert_prices(quotes, ts)
        await self.broadcast({
            "type": "prices", "ts": ts, "source": self.prices.source,
            "quotes": [{k: q.get(k) for k in ("symbol", "price", "change_1h", "change_24h", "move_15m", "volume_24h", "tick", "shocked")}
                       for q in quotes],
        })
        if self.state["crypto"]["status"] == "idle":
            await self.set_desk("crypto", "watching")
        events = [e for e in self.prices.events() if self._cool(e)]
        events.sort(key=lambda e: {"MOVE": 0, "LEVEL_BREAK": 1, "VOLUME_SPIKE": 2}[e.kind])
        for ev in events[:2]:
            await self._crypto_event(ev, quotes)
        if random.random() < 0.01:
            await self.db.prune_prices()

    def _cool(self, ev: MarketEvent) -> bool:
        key, now = (ev.kind, ev.symbol), time.time()
        if now - self._cooldowns.get(key, 0) < EVENT_COOLDOWN[ev.kind]:
            return False
        self._cooldowns[key] = now
        return True

    async def _crypto_event(self, ev: MarketEvent, quotes: list[dict[str, Any]]) -> None:
        quote = next(q for q in quotes if q["symbol"] == ev.symbol)
        await self.set_desk("crypto", "analyzing", f"{ev.symbol}: {ev.kind.replace('_', ' ').lower()}…", "neutral")
        await self.log("crypto", "info", f"Detected {ev.kind}: {ev.detail}")
        out = await self.desks["crypto"].interpret(ev, quote, self.prices.source)
        kind = {"BULLISH": "bull", "BEARISH": "bear"}.get(out["bias"], "neutral")
        await self.set_desk("crypto", "callout", out["callout"], kind)
        await self.log("crypto", "callout", f"[{out['bias']} / {out['conviction']}] {out['callout']}")
        await self.push_stats()
        self._later(self._idle_later("crypto", 9, only_if="callout"))
        if ev.kind == "MOVE":
            await self.wake_risk({"type": "PRICE_MOVE", "symbol": ev.symbol, "move_pct": round(ev.move_pct, 2),
                                  "detail": ev.detail})

    # ------------------------------------------------------------------ news loop
    async def _news_tick(self) -> None:
        await self.set_desk("news", "fetching")
        items = await self.news.fetch()
        if self.news.last_failed and not self.news.last_ok:
            await self.log("news", "warn", "All RSS feeds unreachable this cycle. Will retry.")
        fresh = []
        for it in items:
            if it["guid"] in self._seen_guids:
                continue
            self._seen_guids.add(it["guid"])
            if not await self.db.headline_exists(it["guid"]):
                fresh.append(it)
        if self._first_news and len(fresh) > MAX_NEW_HEADLINES:
            await self.log("news", "info", f"First sweep found {len(fresh)} stories; filing the newest {MAX_NEW_HEADLINES}.")
        self._first_news = False
        fresh = fresh[:MAX_NEW_HEADLINES]
        if not fresh:
            await self.set_desk("news", "idle")
            return
        await self.log("news", "info", f"{len(fresh)} new headline(s) from {', '.join(self.news.last_ok)}. Tagging…")
        await self._file_headlines(fresh)

    async def _file_headlines(self, raw: list[dict[str, Any]]) -> None:
        await self.set_desk("news", "typing")
        tagged = await self.desks["news"].process(raw)
        await self.push_stats()
        woke = False
        for h in tagged:
            h["ts"] = time.time()
            hid = await self.db.insert_headline(h)
            stored = await self.db.get_headline(hid) if hid else None
            if not stored:
                continue
            await self.broadcast({"type": "headline", "headline": stored})
            arrow = {"BULLISH": "▲", "BEARISH": "▼"}.get(h["sentiment"], "•")
            kind = {"BULLISH": "bull", "BEARISH": "bear"}.get(h["sentiment"], "neutral")
            await self.set_desk("news", "reporting", f"{'/'.join(h['tickers'][:2])} {arrow} {h['sentiment']}", kind)
            await self.log("news", "headline", f"[{h['impact']}] {'/'.join(h['tickers'])} {h['sentiment']}: {h['summary']}")
            if h["impact"] == "HIGH" and not woke:
                woke = True
                await self.wake_risk({"type": "HIGH_IMPACT_NEWS", "symbol": next((t for t in h["tickers"] if t not in ("MARKET", "MACRO")), "BTC"),
                                      "headline": h["title"], "headline_id": stored["id"], "simulated": bool(h.get("simulated"))})
            await asyncio.sleep(1.6)
        await self.set_desk("news", "idle")

    # ------------------------------------------------------------------ risk desk
    async def wake_risk(self, trigger: dict[str, Any]) -> None:
        await self.log("risk", "info", f"Woken by {trigger['type']} on {trigger.get('symbol')}.")
        await self.risk_queue.put({**trigger, "ts": time.time()})

    async def _risk_worker(self) -> None:
        recent: dict[str, float] = {}
        while True:
            trig = await self.risk_queue.get()
            await self._resume.wait()
            await asyncio.sleep(4)  # let a near-simultaneous news + price trigger arrive together
            batch = [trig]
            while not self.risk_queue.empty():
                batch.append(self.risk_queue.get_nowait())
            sym = trig.get("symbol") or "BTC"
            if time.time() - recent.get(sym, 0) < 60 and len(batch) == 1:
                await self.log("risk", "info", f"Already assessed {sym} in the last minute; skipping duplicate.")
                continue
            recent[sym] = time.time()
            try:
                await self._assess(batch)
            except Exception as e:  # noqa: BLE001
                await self.log("risk", "error", f"Assessment failed: {e}")
                await self.set_desk("risk", "idle")

    async def _assess(self, batch: list[dict[str, Any]]) -> None:
        main = next((t for t in batch if t["type"] == "PRICE_MOVE"), batch[0])
        trigger = {**main, "all_triggers": [{k: v for k, v in t.items() if k != "ts"} for t in batch]}
        live_drills = [{k: v for k, v in d.items() if k != "ts"} for d in self.drills if time.time() - d["ts"] < 1800]
        if live_drills:
            trigger["active_drills"] = live_drills
        await self.set_desk("risk", "alert", f"⚠ Checking {main.get('symbol')}…", "alert")
        now = time.time()
        heads = await self.db.recent_headlines(hours=2, limit=25)
        for h in heads:
            h["minutes_ago"] = round((now - h["ts"]) / 60, 1)
        quotes = list(self.prices.last.values())
        alerts = await self.db.recent_alerts(hours=6, limit=5)
        res = await self.desks["risk"].assess(trigger, quotes, heads, alerts, self.prices.source)
        move = main.get("move_pct")
        if move is None:
            q = self.prices.last.get(main.get("symbol") or "")
            move = round(q.get("move_15m") or 0, 2) if q else None
        alert = {"symbol": main.get("symbol"), "trigger": main["type"], "move_pct": move, **res, "ts": time.time()}
        alert["id"] = await self.db.insert_alert(alert)
        await self.broadcast({"type": "alert", "alert": {k: v for k, v in alert.items() if k != "linked_headlines"}})
        await self.log("risk", "alert", f"{res['severity']} / {res['classification']}: {res['reasoning']}")
        await self.push_stats()
        kind = "alert" if res["severity"] in ("HIGH", "CRITICAL") else "warn"
        await self.set_desk("risk", "memo", res["memo"], kind)  # UI walks the memo over to the Analyst
        await asyncio.sleep(4)
        await self.log("analyst", "info", f"Memo received from Risk Desk: {res['memo']}")
        self._later(self._idle_later("risk", 8, only_if="memo"))

    # ------------------------------------------------------------------ analyst desk
    async def _brief_scheduler(self) -> None:
        while True:
            now = datetime.now(TZ)
            nxt = now.replace(hour=BRIEF_HOUR, minute=0, second=0, microsecond=0)
            if nxt <= now:
                nxt += timedelta(days=1)
            self.next_brief_at = nxt
            await asyncio.sleep((nxt - now).total_seconds())
            await self._resume.wait()
            await self.generate_brief("schedule")

    async def generate_brief(self, reason: str = "manual") -> dict[str, Any] | None:
        if self._brief_lock.locked():
            await self.log("analyst", "info", "Already writing a brief.")
            return None
        async with self._brief_lock:
            await self.set_desk("analyst", "synthesizing", "SYNTHESIZING BRIEF…", "neutral")
            await self.log("analyst", "info", f"Morning Brief requested ({reason}). Reading the last 24h of floor logs.")
            prices = await self.db.price_summary(24)
            for p in prices:
                first, last = p.get("first_price"), p.get("last_price")
                p["change_window_pct"] = round((last / first - 1) * 100, 2) if first and last else None
            heads = await self.db.recent_headlines(24, 40)
            alerts = await self.db.recent_alerts(24, 15)
            callouts = [l for l in await self.db.recent_logs("crypto", 24, 40) if l["level"] == "callout"]
            data = {
                "generated_at": datetime.now(TZ).strftime("%A %d %B %Y, %H:%M %Z"),
                "prices": prices,
                "headlines": [{k: h[k] for k in ("title", "source", "tickers", "sentiment", "impact", "summary", "simulated")} for h in heads],
                "alerts": [{k: a[k] for k in ("symbol", "trigger", "move_pct", "severity", "classification", "reasoning", "memo")} for a in alerts],
                "crypto_callouts": [c["message"] for c in callouts],
                "drills": [{k: v for k, v in d.items() if k != "ts"} for d in self.drills if time.time() - d["ts"] < 86400],
            }
            content = await self.desks["analyst"].brief(data)
            model = self.desks["analyst"].model if self.desks["analyst"].ai_enabled else "rules-template"
            bid = await self.db.insert_brief(content, model)
            brief = {"id": bid, "content": content, "model": model, "ts": time.time()}
            await self.broadcast({"type": "brief", "brief": brief})
            await self.log("analyst", "info", "Morning Brief published to the floor.")
            await self.push_stats()
            await self.set_desk("analyst", "done", "Brief ready!", "bull")
            self._later(self._idle_later("analyst", 10, only_if="done"))
            return brief

    # ------------------------------------------------------------------ controls
    async def simulate_shock(self) -> None:
        sym = random.choice(["BTC", "ETH", "SOL"])
        title = "BREAKING (SIMULATED): " + random.choice(SHOCK_HEADLINES)
        await self.log("system", "warn", f"Market shock drill: {sym} dumped and a fake breaking headline injected.")
        shocks = {sym: -round(random.uniform(4.0, 6.0), 2)}
        for other in ("BTC", "ETH", "SOL"):
            if other != sym:
                shocks[other] = -round(random.uniform(1.5, 3.0), 2)
        for s, pct_move in shocks.items():
            self.prices.inject_shock(s, pct_move)
        self.drills.append({"time": datetime.now(TZ).strftime("%H:%M %Z"), "ts": time.time(), "headline": title,
                            "artificial_drop_pct": shocks,
                            "note": "These drops were injected on top of real prices and fade out over ~15-30 minutes."})
        fake = {"guid": f"sim:{time.time()}", "title": title, "link": "", "source": "SIMULATION",
                "published": datetime.now(TZ).isoformat(timespec="seconds"), "simulated": True}
        self._seen_guids.add(fake["guid"])
        await asyncio.gather(self._price_tick(), self._file_headlines([fake]))

    async def set_paused(self, paused: bool) -> None:
        self.paused = paused
        if paused:
            self._resume.clear()
        else:
            self._resume.set()
        await self.log("system", "info", "Floor paused." if paused else "Floor resumed.")
        await self.broadcast({"type": "floor", "paused": paused})

    # ------------------------------------------------------------------ snapshot for new clients
    async def snapshot(self) -> dict[str, Any]:
        latest = await self.db.latest_brief()
        return {
            "type": "snapshot",
            "paused": self.paused,
            "ai_enabled": self.desks["news"].ai_enabled,
            "price_source": self.prices.source,
            "next_brief_at": self.next_brief_at.isoformat() if self.next_brief_at else None,
            "desks": {d: {**x.info(), **self.state[d], "logs": list(self.logs[d])[-60:]} for d, x in self.desks.items()},
            "quotes": [{k: q.get(k) for k in ("symbol", "price", "change_1h", "change_24h", "move_15m", "volume_24h", "tick", "shocked")}
                       for q in self.prices.last.values()],
            "headlines": await self.db.recent_headlines(24, 25),
            "alerts": await self.db.recent_alerts(24, 10),
            "brief": latest,
            "settings": {"move_threshold_pct": MOVE_PCT, "move_window_min": MOVE_WIN,
                         "price_poll_s": PRICE_POLL, "news_poll_s": NEWS_POLL, "brief_hour": BRIEF_HOUR},
        }
