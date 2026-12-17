"""The four Claude desks.

Each desk has its own model, a cached system prompt (its "desk playbook"), and a forced tool
so the answer always comes back as clean structured data. Token usage and cost are tracked
per desk so the UI can show what each agent is spending.

If ANTHROPIC_API_KEY is missing, every desk falls back to simple rule-based logic so the
floor still runs (the UI shows "RULES MODE").
"""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from anthropic import AsyncAnthropic, BadRequestError

from data_feeds import fmt_price

# ---------------------------------------------------------------------------
# Models and prices (USD per million tokens). Checked against Anthropic's pricing page,
# Dec 2026. Haiku 5.5's rate is for prompts up to 100k tokens, which every desk call is.
# Tuple: (input, output, 5-minute cache write, cache read)
# ---------------------------------------------------------------------------
PRICING: dict[str, tuple[float, float, float, float]] = {
    "claude-haiku-5-5": (0.10, 0.50, 0.125, 0.01),
    "claude-sonnet-5-5": (2.00, 10.00, 2.50, 0.10),
    "claude-opus-5-5": (4.00, 20.00, 5.00, 0.20),
}

MODELS = {
    "news": os.getenv("NEWS_MODEL", "claude-haiku-5-5"),
    "crypto": os.getenv("CRYPTO_MODEL", "claude-haiku-5-5"),
    "risk": os.getenv("RISK_MODEL", "claude-sonnet-5-5"),
    "analyst": os.getenv("ANALYST_MODEL", "claude-opus-5-5"),
}

LogFn = Callable[[str, str, str], Awaitable[None]]  # (desk, level, message)

COMMON_RULES = """
House rules for every desk on this floor:
- You are part of a small crypto trading floor that runs inside a teaching and demo app.
- Be precise and brief. Traders read your output on a small screen in a few seconds.
- Never invent prices, numbers, sources or events. Use only the data you are given. If the data is thin, say so.
- Items marked "simulated": true are drills injected by the user to test the floor. Treat them as real for the
  purpose of the exercise, but never present them as real-world news.
- No investment advice to the public: you are writing internal desk notes, not recommendations to buy or sell.
- Tickers are upper-case symbols such as BTC, ETH, SOL, BNB, XRP, DOGE. Use "MARKET" when a story affects crypto
  broadly rather than one coin, and "MACRO" for rates, inflation, the dollar or equities.
- Always answer by calling the tool you are given, exactly once, with every required field filled in.
""".strip()

NEWS_PROMPT = f"""
You are the NEWS DESK on a crypto trading floor. You read raw RSS headlines and file each one as a clean,
tagged desk note.

For every headline you receive, decide:
1. tickers: the coins the story is actually about. Map names to symbols (Bitcoin -> BTC, Ether/Ethereum -> ETH,
   Solana -> SOL, BNB/Binance Coin -> BNB, Ripple/XRP -> XRP, Dogecoin -> DOGE). Add other liquid coins if they
   are clearly the subject. Use ["MARKET"] for industry-wide stories and ["MACRO"] for central banks, inflation,
   jobs data, the dollar or stock indices. Never leave the list empty.
2. sentiment: BULLISH, BEARISH or NEUTRAL for the tagged tickers over the next few hours. Judge the likely market
   reaction, not the tone of the writing. Explainers, opinion pieces, price recaps and "what to watch" stories
   are usually NEUTRAL.
3. impact: how likely this is to move prices right now.
   - HIGH: exchange hacks or exploits, withdrawal halts, insolvency, major regulatory actions (SEC/CFTC lawsuits,
     ETF approvals or rejections, country-level bans), surprise central bank moves, liquidations cascades,
     stablecoin de-pegs, large protocol failures.
   - MEDIUM: notable fund flows, big partnerships, upgrades with dates, large company treasury purchases or sales,
     scheduled macro data.
   - LOW: everything else, including recaps of moves that already happened.
4. summary: one plain-English sentence (max 25 words) a junior trader would understand. Say what happened and
   why it matters. No hype words, no emojis.

Be conservative with HIGH: a busy news day might have one or two. Recycled or follow-up stories are rarely HIGH.

{COMMON_RULES}
""".strip()

CRYPTO_PROMPT = f"""
You are the CRYPTO DESK on a trading floor. A Python engine watches live prices and hands you events it has
detected with simple maths. Your job is to turn one event into a short trader callout for the floor.

Event types you will see:
- MOVE: the coin moved more than the threshold within the detection window (for example 2.5% in 15 minutes).
- LEVEL_BREAK: price crossed a round-number level (for example BTC through 100,000). Round numbers matter because
  many traders place orders around them, so breaks can speed up or snap back.
- VOLUME_SPIKE: 24h trading volume jumped sharply between two polls, meaning a burst of trading just happened.

How to write the callout:
- One line, maximum 140 characters, in desk shorthand a trader can read in two seconds.
  Good: "SOL rips through 200 on a volume burst, +3.1% in 15m. Watch 200 as support on any pullback."
  Good: "BTC loses 95k, -2.8% in 15m. No headline yet, looks flow-driven. Eyes on 94k."
- Lead with the coin and what happened, then the single most useful thing to watch.
- Use the numbers you are given. Do not invent levels that are not implied by the data (the next round number
  in the direction of travel is fine).
- bias: BULLISH, BEARISH or NEUTRAL for the next hour based only on this event.
- conviction: LOW, MEDIUM or HIGH. Use HIGH only when price move, level break and volume all agree.
- If the price source is "simulated", the market data is a simulation: write the callout normally but do not
  claim it reflects the real market.

{COMMON_RULES}
""".strip()

RISK_PROMPT = f"""
You are the RISK DESK on a crypto trading floor. You sleep until something unusual happens. You are woken when
the Crypto Desk detects a large fast move, or the News Desk files a HIGH impact headline. You receive the trigger,
current prices with 1h/24h/15m changes, the last two hours of tagged headlines, and recent risk alerts.

Your job is to decide what is going on and how worried the floor should be.

1. classification (pick one):
   - NEWS_DRIVEN: a specific headline plausibly explains the move (same coin or the whole market, published
     shortly before or during the move, sentiment matches the direction).
   - LIQUIDITY_SWEEP: a fast move with no supporting headline that looks like stops being run or leveraged
     positions being liquidated, often through a round number, often partly reversing.
   - ANOMALY: the data does not fit either story (for example a big move in one coin only with no news, a move
     that contradicts the news, or a high-impact headline with no price reaction yet). Also use ANOMALY when the
     data is too thin to judge.
2. severity:
   - LOW: normal volatility, no action needed beyond watching.
   - MEDIUM: worth telling the analyst; positions in this coin should be checked.
   - HIGH: fast, large or spreading move, or a credible threat such as a hack or halt; reduce or hedge exposure.
   - CRITICAL: market-wide stress (several majors falling together, exchange or stablecoin failure). Everyone
     on the floor should stop and look.
   Scale with size and breadth: a 2.5% move in one coin with a clear headline is usually LOW or MEDIUM. A 4%+
   drop across BTC, ETH and SOL with a hack headline is HIGH or CRITICAL.
3. reasoning: two or three plain sentences linking the evidence (which headline, which numbers).
4. memo: one line (max 120 characters) for the Analyst Desk, starting with the severity, e.g.
   "HIGH: BTC -4.1% in 15m on exchange withdrawal halt; ETH, SOL following. Check exposure."
5. linked_headlines: the ids of the headlines you relied on (empty list if none).

DRILLS: if the trigger contains "active_drills", the user is running a market-shock drill. Each drill lists the exact
artificial drop it added to each coin and a fake "BREAKING (SIMULATED)" headline. If the move you are assessing is about
the size of a drill drop on that coin, the drill caused it: classify it against the simulated headline (NEWS_DRIVEN),
start the memo with the severity followed by "(drill)", and never link it to a real headline. Only blame a real
headline for the part of the move left over after subtracting the drill.

Be calm and specific. Overreacting costs as much as underreacting.

{COMMON_RULES}
""".strip()

ANALYST_PROMPT = f"""
You are the ANALYST DESK, the senior strategist on a crypto trading floor. Once a day (or when the user presses
the button) you read the floor's logs from the last 24 hours and write the Morning Brief that everyone reads
before the session.

You receive JSON with: a 24h price summary per coin (first, last, high, low, 24h change, data source),
tagged headlines from the News Desk, risk alerts from the Risk Desk, and callouts from the Crypto Desk.

Write the brief in Markdown with exactly these four sections and nothing before the first heading:

## Market Overview
Two to four sentences: the overall tone, the biggest movers with numbers, and how wide the 24h ranges were.

## Key Catalysts
Three to five bullet points. Each links a headline or theme to the coins it moved (or failed to move).
Group related stories. Skip noise.

## Risk Radar
Bullet points for each meaningful risk alert or open concern, with its severity in bold, e.g. **HIGH**.
If there were no alerts, say the tape was quiet and name the one thing most likely to change that.

## Watchlist
Three to five bullets of specific things to watch today: coins, levels implied by the data, scheduled events
mentioned in the headlines. Each bullet starts with the ticker in bold.

Style: institutional, crisp, plain English. Short sentences. Numbers with signs and percent (e.g. -3.2%).
Under 350 words. No emojis. No disclaimers beyond what is needed.
If the price source is "simulated", add one italic line at the very end: "_Prices on this floor were simulated._"
If any items are simulated drills, label them "(drill)" where you mention them.
The "drills" list records every market-shock drill: its time and the exact artificial drop (in %) that was added on
top of the real price of each coin. Those drops are fake. When you describe price moves, ranges or lows, strip the
drill out: say what the real move was (the logged move minus the artificial drop, roughly) and never present a
drill-driven drop or low as a real market move. Mention once, in Market Overview, that a drill ran and which coins
it touched. Risk alerts raised during a drill are drill alerts: label them "(drill)" in Risk Radar.
Never invent numbers, events or levels that are not supported by the data.

{COMMON_RULES.replace("- Always answer by calling the tool you are given, exactly once, with every required field filled in.", "- Answer with the Markdown brief only.")}
""".strip()


# ---------------------------------------------------------------------------
# Tools (forced) so desks always return structured data
# ---------------------------------------------------------------------------
SENT = ["BULLISH", "BEARISH", "NEUTRAL"]
NEWS_TOOL = {
    "name": "file_headlines",
    "description": "File tagged desk notes for every headline you were given.",
    "input_schema": {
        "type": "object",
        "properties": {
            "items": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "id": {"type": "string", "description": "The headline id exactly as given."},
                        "tickers": {"type": "array", "items": {"type": "string"}},
                        "sentiment": {"type": "string", "enum": SENT},
                        "impact": {"type": "string", "enum": ["LOW", "MEDIUM", "HIGH"]},
                        "summary": {"type": "string"},
                    },
                    "required": ["id", "tickers", "sentiment", "impact", "summary"],
                },
            }
        },
        "required": ["items"],
    },
}
CRYPTO_TOOL = {
    "name": "trader_callout",
    "description": "Post one short callout to the trading floor about the event.",
    "input_schema": {
        "type": "object",
        "properties": {
            "callout": {"type": "string", "description": "Max 140 characters."},
            "bias": {"type": "string", "enum": SENT},
            "conviction": {"type": "string", "enum": ["LOW", "MEDIUM", "HIGH"]},
        },
        "required": ["callout", "bias", "conviction"],
    },
}
RISK_TOOL = {
    "name": "risk_assessment",
    "description": "File the risk desk's assessment of the trigger.",
    "input_schema": {
        "type": "object",
        "properties": {
            "classification": {"type": "string", "enum": ["NEWS_DRIVEN", "LIQUIDITY_SWEEP", "ANOMALY"]},
            "severity": {"type": "string", "enum": ["LOW", "MEDIUM", "HIGH", "CRITICAL"]},
            "reasoning": {"type": "string"},
            "memo": {"type": "string", "description": "One line for the Analyst Desk, max 120 characters."},
            "linked_headlines": {"type": "array", "items": {"type": "string"}},
        },
        "required": ["classification", "severity", "reasoning", "memo", "linked_headlines"],
    },
}


@dataclass
class DeskStats:
    calls: int = 0
    errors: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    cost_usd: float = 0.0

    def as_dict(self) -> dict[str, Any]:
        return {**self.__dict__, "cost_usd": round(self.cost_usd, 6)}


@dataclass
class Desk:
    id: str
    name: str
    model: str
    system_prompt: str
    client: AsyncAnthropic | None
    log: LogFn
    tool: dict[str, Any] | None = None
    stats: DeskStats = field(default_factory=DeskStats)
    forced_tool: bool = True  # some models (e.g. Sonnet 5.5) reject forced tool_choice; we then fall back to "auto"

    @property
    def ai_enabled(self) -> bool:
        return self.client is not None

    def info(self) -> dict[str, Any]:
        return {
            "id": self.id, "name": self.name, "model": self.model,
            "system_prompt": self.system_prompt, "stats": self.stats.as_dict(),
            "mode": "CLAUDE" if self.ai_enabled else "RULES",
        }

    def _account(self, usage: Any) -> None:
        p_in, p_out, p_w, p_r = PRICING.get(self.model, (0, 0, 0, 0))
        it = getattr(usage, "input_tokens", 0) or 0
        ot = getattr(usage, "output_tokens", 0) or 0
        cw = getattr(usage, "cache_creation_input_tokens", 0) or 0
        cr = getattr(usage, "cache_read_input_tokens", 0) or 0
        s = self.stats
        s.calls += 1
        s.input_tokens += it
        s.output_tokens += ot
        s.cache_write_tokens += cw
        s.cache_read_tokens += cr
        s.cost_usd += (it * p_in + ot * p_out + cw * p_w + cr * p_r) / 1_000_000

    async def _call(self, user: str, max_tokens: int) -> Any:
        assert self.client
        kwargs: dict[str, Any] = {
            "model": self.model,
            "max_tokens": max_tokens,
            # Cached desk playbook. Tools sit before the system prompt in the cache prefix, so this
            # breakpoint caches both. Caching only kicks in once the prefix passes the model's minimum length.
            "system": [{"type": "text", "text": self.system_prompt, "cache_control": {"type": "ephemeral"}}],
            "messages": [{"role": "user", "content": user}],
        }
        if self.tool:
            kwargs["tools"] = [self.tool]
            if self.forced_tool:
                kwargs["tool_choice"] = {"type": "tool", "name": self.tool["name"]}
            else:
                kwargs["tool_choice"] = {"type": "auto"}
                kwargs["messages"] = [{"role": "user", "content": f"{user}\n\nAnswer by calling the {self.tool['name']} tool."}]
        try:
            resp = await self.client.messages.create(**kwargs)
        except BadRequestError as e:
            if not (self.tool and self.forced_tool and "tool_choice" in str(e)):
                raise
            self.forced_tool = False
            await self.log(self.id, "info", f"{self.model} doesn't support forced tool use; switching to auto tool choice.")
            return await self._call(user, max_tokens)
        self._account(resp.usage)
        return resp

    async def call_tool(self, user: str, max_tokens: int = 1024) -> dict[str, Any] | None:
        try:
            resp = await self._call(user, max_tokens)
            data: dict[str, Any] | None = None
            for block in resp.content:
                if getattr(block, "type", "") == "tool_use":
                    data = dict(block.input)
                    break
            if data is None:
                # with auto tool choice a model may answer in plain JSON instead of calling the tool
                text = "".join(getattr(b, "text", "") for b in resp.content)
                m = re.search(r"\{.*\}", text, re.S)
                if not m:
                    raise RuntimeError(f"model did not call the tool (stop_reason={resp.stop_reason})")
                data = dict(json.loads(m.group(0)))
            if isinstance(data.get("input"), dict):  # model echoed a tool-call wrapper
                data = data["input"]
            assert self.tool
            missing = [k for k in self.tool["input_schema"].get("required", []) if k not in data]
            if missing:
                raise RuntimeError(f"answer missing {missing} (stop_reason={resp.stop_reason})")
            return data
        except Exception as e:  # noqa: BLE001
            self.stats.errors += 1
            await self.log(self.id, "error", f"Claude call failed ({type(e).__name__}: {str(e)[:160]}); using rules.")
            return None

    async def call_text(self, user: str, max_tokens: int = 1800) -> str | None:
        try:
            resp = await self._call(user, max_tokens)
            return "".join(getattr(b, "text", "") for b in resp.content).strip() or None
        except Exception as e:  # noqa: BLE001
            self.stats.errors += 1
            await self.log(self.id, "error", f"Claude call failed ({type(e).__name__}: {str(e)[:160]}); using template.")
            return None


# ---------------------------------------------------------------------------
# Rule-based fallbacks (used when there is no API key or a call fails)
# ---------------------------------------------------------------------------
NAME_TO_TICKER = {
    "bitcoin": "BTC", "btc": "BTC", "ether": "ETH", "ethereum": "ETH", "eth": "ETH", "solana": "SOL", "sol": "SOL",
    "bnb": "BNB", "binance coin": "BNB", "xrp": "XRP", "ripple": "XRP", "dogecoin": "DOGE", "doge": "DOGE",
}
BULL = ["surge", "rally", "soar", "jump", "gain", "record high", "approv", "inflow", "rise", "climb", "bull", "rebound", "all-time high"]
BEAR = ["regulator", "emergency", "action against", "plunge", "drop", "fall", "crash", "hack", "exploit", "lawsuit", "ban", "outflow", "slump", "sink", "liquidat", "halt", "bear", "sue", "selloff", "sell-off", "de-peg", "depeg"]
HIGH = ["hack", "exploit", "halt", "withdrawals", "sec ", "lawsuit", "etf", "ban", "bankrupt", "insolven", "de-peg", "depeg", "liquidation", "emergency"]
MACRO = ["fed ", "federal reserve", "inflation", "cpi", "rate cut", "rate hike", "jobs report", "treasury", "s&p", "nasdaq", "dollar"]


def rule_headline(h: dict[str, Any]) -> dict[str, Any]:
    t = " " + h["title"].lower() + " "
    tickers = sorted({v for k, v in NAME_TO_TICKER.items() if re.search(rf"\b{re.escape(k)}\b", t)})
    if not tickers:
        tickers = ["MACRO"] if any(w in t for w in MACRO) else ["MARKET"]
    b = sum(bool(re.search(rf"\b{re.escape(w)}", t)) for w in BULL)
    s = sum(bool(re.search(rf"\b{re.escape(w)}", t)) for w in BEAR)
    sentiment = "BULLISH" if b > s else "BEARISH" if s > b else "NEUTRAL"
    impact = "HIGH" if any(w in t for w in HIGH) else "LOW"
    return {"tickers": tickers, "sentiment": sentiment, "impact": impact, "summary": h["title"][:160]}


def rule_severity(move: float, breadth: int, news: bool) -> str:
    a = abs(move)
    sev = "LOW" if a < 3 else "MEDIUM" if a < 5 else "HIGH" if a < 8 else "CRITICAL"
    if breadth >= 3 and sev in ("MEDIUM", "HIGH"):
        sev = {"MEDIUM": "HIGH", "HIGH": "CRITICAL"}[sev]
    if news and sev == "LOW":
        sev = "MEDIUM"
    return sev


# ---------------------------------------------------------------------------
# Desk behaviours
# ---------------------------------------------------------------------------
class NewsDesk(Desk):
    async def process(self, headlines: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Tag a batch of raw headlines. Returns headlines with tickers/sentiment/impact/summary added."""
        results: dict[str, dict[str, Any]] = {}
        if self.ai_enabled and headlines:
            payload = [{"id": str(i), "title": h["title"], "source": h.get("source", ""),
                        "published": h.get("published", ""), "simulated": bool(h.get("simulated"))}
                       for i, h in enumerate(headlines)]
            out = await self.call_tool(
                "Tag these headlines. Return one item per headline, using the same id.\n\n"
                + json.dumps(payload, ensure_ascii=False),
                max_tokens=1000 + 150 * len(headlines),
            )
            if out:
                for it in out.get("items", []):
                    results[str(it.get("id"))] = it
        tagged = []
        for i, h in enumerate(headlines):
            r = results.get(str(i)) or rule_headline(h)
            tickers = [str(t).upper()[:10] for t in (r.get("tickers") or ["MARKET"])][:5]
            tagged.append({
                **h,
                "tickers": tickers,
                "sentiment": r.get("sentiment") if r.get("sentiment") in SENT else "NEUTRAL",
                "impact": r.get("impact") if r.get("impact") in ("LOW", "MEDIUM", "HIGH") else "LOW",
                "summary": str(r.get("summary") or h["title"])[:300],
            })
        return tagged


class CryptoDesk(Desk):
    async def interpret(self, event: Any, quote: dict[str, Any], source: str) -> dict[str, Any]:
        if self.ai_enabled:
            out = await self.call_tool(
                "Write a callout for this event.\n\n" + json.dumps({
                    "event": {"type": event.kind, "symbol": event.symbol, "detail": event.detail, **event.data},
                    "quote": {k: quote.get(k) for k in ("symbol", "price", "change_1h", "change_24h", "move_15m", "volume_24h")},
                    "price_source": source,
                }, default=float),
                max_tokens=1200,
            )
            if out and out.get("callout"):
                return {"callout": str(out["callout"])[:200], "bias": out.get("bias", "NEUTRAL"),
                        "conviction": out.get("conviction", "LOW")}
        m = quote.get("move_15m") or 0
        bias = "BULLISH" if m > 0 else "BEARISH" if m < 0 else "NEUTRAL"
        return {"callout": f"{event.detail}. Price {fmt_price(quote['price'])}, 24h {quote.get('change_24h') or 0:+.2f}%.",
                "bias": bias, "conviction": "LOW"}


class RiskDesk(Desk):
    async def assess(self, trigger: dict[str, Any], quotes: list[dict[str, Any]], headlines: list[dict[str, Any]],
                     alerts: list[dict[str, Any]], source: str) -> dict[str, Any]:
        hl = [{"id": str(h["id"]), "title": h["title"], "tickers": h["tickers"], "sentiment": h["sentiment"],
               "impact": h["impact"], "summary": h["summary"], "minutes_ago": h.get("minutes_ago"),
               "simulated": h.get("simulated", False)} for h in headlines[:25]]
        if self.ai_enabled:
            out = await self.call_tool(
                "Assess this trigger.\n\n" + json.dumps({
                    "trigger": trigger,
                    "prices": [{k: q.get(k) for k in ("symbol", "price", "move_15m", "change_1h", "change_24h")} for q in quotes],
                    "price_source": source,
                    "headlines_last_2h": hl,
                    "recent_alerts": [{k: a[k] for k in ("symbol", "severity", "classification", "memo")} for a in alerts[:5]],
                }, default=float),
                max_tokens=3000,
            )
            if out and out.get("severity") and out.get("memo"):
                return {
                    "classification": out.get("classification", "ANOMALY"),
                    "severity": out["severity"],
                    "reasoning": str(out.get("reasoning", ""))[:1000],
                    "memo": str(out["memo"])[:200],
                    "linked_headlines": out.get("linked_headlines", []),
                }
        # rules
        sym = trigger.get("symbol")
        move = trigger.get("move_pct") or next((q.get("move_15m") or 0 for q in quotes if q["symbol"] == sym), 0)
        breadth = sum(1 for q in quotes if abs(q.get("move_15m") or 0) >= 2)
        related = [h for h in hl if sym in h["tickers"] or "MARKET" in h["tickers"]]
        news = bool(related) or trigger.get("type") == "HIGH_IMPACT_NEWS"
        sev = rule_severity(move, breadth, news)
        cls = "NEWS_DRIVEN" if related else "LIQUIDITY_SWEEP" if abs(move) >= 2.5 else "ANOMALY"
        why = (f"{sym} {move:+.2f}% in 15m, {breadth} coin(s) moving 2%+. "
               + (f"Related headline: {related[0]['title']}." if related else "No matching headline in the last 2h."))
        return {"classification": cls, "severity": sev, "reasoning": why,
                "memo": f"{sev}: {sym} {move:+.2f}% in 15m ({cls.replace('_', ' ').lower()}).",
                "linked_headlines": [related[0]["id"]] if related else []}


class AnalystDesk(Desk):
    async def brief(self, data: dict[str, Any]) -> str:
        if self.ai_enabled:
            text = await self.call_text(
                "Write today's Morning Brief from the floor data below.\n\n" + json.dumps(data, default=float, ensure_ascii=False),
                max_tokens=4000,
            )
            if text:
                return text
        return template_brief(data)


def _strip_sev(memo: str) -> str:
    return re.sub(r"^[A-Z]+:\s*", "", memo)


def template_brief(d: dict[str, Any]) -> str:
    prices = d.get("prices", [])
    lines = ["## Market Overview"]
    if prices:
        movers = sorted(prices, key=lambda p: abs(p.get("change_24h") or 0), reverse=True)
        lines.append("Biggest 24h movers: " + ", ".join(
            f"{p['symbol']} {(p.get('change_24h') or 0):+.2f}%" for p in movers[:3]) + ".")
    else:
        lines.append("No price data recorded in the last 24 hours.")
    lines += ["", "## Key Catalysts"]
    hs = [h for h in d.get("headlines", []) if h.get("impact") in ("HIGH", "MEDIUM")][:5] or d.get("headlines", [])[:3]
    lines += [f"- {h['title']} ({', '.join(h['tickers'])}, {h['sentiment'].lower()})" for h in hs] or ["- No headlines filed."]
    lines += ["", "## Risk Radar"]
    lines += [f"- **{a['severity']}** {_strip_sev(a['memo'])}" for a in d.get("alerts", [])[:5]] or ["- Quiet tape: no risk alerts."]
    lines += ["", "## Watchlist"]
    lines += [f"- **{p['symbol']}** last {fmt_price(p['last_price'])}, 24h range {fmt_price(p['low'])} to {fmt_price(p['high'])}" for p in prices[:4]]
    if any(p.get("source") == "simulated" for p in prices):
        lines += ["", "_Prices on this floor were simulated._"]
    lines += ["", "_Template brief: Claude was not available, so this was assembled by rules._"]
    return "\n".join(lines)


def build_desks(log: LogFn) -> dict[str, Desk]:
    key = os.getenv("ANTHROPIC_API_KEY", "").strip()
    client = AsyncAnthropic(api_key=key) if key else None
    return {
        "news": NewsDesk("news", "News Desk", MODELS["news"], NEWS_PROMPT, client, log, NEWS_TOOL),
        "crypto": CryptoDesk("crypto", "Crypto Desk", MODELS["crypto"], CRYPTO_PROMPT, client, log, CRYPTO_TOOL),
        "risk": RiskDesk("risk", "Risk Desk", MODELS["risk"], RISK_PROMPT, client, log, RISK_TOOL),
        "analyst": AnalystDesk("analyst", "Analyst Desk", MODELS["analyst"], ANALYST_PROMPT, client, log, None),
    }
