import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import TradingFloorCanvas from "./components/TradingFloorCanvas";
import DeskInspector from "./components/DeskInspector";
import MorningBriefModal from "./components/MorningBriefModal";
import { useFloor } from "./useFloor";
import { DESK_IDS, type Alert, type DeskId, type Headline, type Quote } from "./types";

const pct = (v: number | null | undefined) => (v == null ? "—" : `${v >= 0 ? "+" : ""}${v.toFixed(2)}%`);
const tone = (v: number | null | undefined) => (v == null ? "text-dim" : v > 0 ? "text-bull" : v < 0 ? "text-bear" : "text-ink");
const price = (p: number) =>
  p >= 1000 ? p.toLocaleString("en-US", { maximumFractionDigits: 0 }) : p >= 1 ? p.toFixed(2) : p.toFixed(4);
const ago = (ts: number) => {
  const m = Math.round((Date.now() / 1000 - ts) / 60);
  return m < 1 ? "just now" : m < 60 ? `${m}m ago` : `${Math.floor(m / 60)}h ago`;
};

const SEV: Record<string, string> = {
  LOW: "bg-edge text-ink",
  MEDIUM: "bg-gold text-night",
  HIGH: "bg-coral text-night",
  CRITICAL: "bg-bear text-night blink",
};

export default function App() {
  const { state, send } = useFloor();
  const [selected, setSelected] = useState<DeskId | null>(null);
  const [briefOpen, setBriefOpen] = useState(false);
  const [crt, setCrt] = useState(() => {
    try {
      return localStorage.getItem("ptf-crt") !== "off";
    } catch {
      return true;
    }
  });
  const seenBrief = useRef(0);

  useEffect(() => {
    try {
      localStorage.setItem("ptf-crt", crt ? "on" : "off");
    } catch {
      /* storage unavailable */
    }
  }, [crt]);

  // pop the newspaper open whenever a fresh brief lands
  useEffect(() => {
    if (state.briefSeq > seenBrief.current) {
      seenBrief.current = state.briefSeq;
      setBriefOpen(true);
    }
  }, [state.briefSeq]);

  const totalCost = useMemo(
    () => (state.desks ? DESK_IDS.reduce((a, id) => a + (state.desks?.[id]?.stats.cost_usd ?? 0), 0) : 0),
    [state.desks],
  );
  const synthesizing = state.desks?.analyst.status === "synthesizing";
  const lastSystem = state.systemLogs[state.systemLogs.length - 1];
  const closeInspector = useCallback(() => setSelected(null), []);
  const closeBrief = useCallback(() => setBriefOpen(false), []);

  return (
    <div className={`min-h-screen ${crt ? "crt-page" : ""}`}>
      <div className="mx-auto max-w-[1400px] px-3 py-4 sm:px-5">
        {/* header */}
        <header className="mb-4 flex flex-wrap items-center justify-between gap-3">
          <h1 className="font-pixel text-[18px] leading-tight text-gold sm:text-[24px]">
            PIXEL <span className="text-ink">TRADING FLOOR</span>
          </h1>
          <div className="flex flex-wrap items-center gap-2 text-[18px]">
            <Pill on={state.connected} onText="● LIVE" offText="○ RECONNECTING" />
            <Pill on={state.aiEnabled} onText="CLAUDE AGENTS" offText="RULES MODE · NO API KEY" />
            <span className={`border-2 border-black px-2 ${state.priceSource === "simulated" ? "bg-gold text-night" : "bg-panel"}`}>
              PRICES: {state.priceSource.toUpperCase()}
            </span>
            <span className="border-2 border-black bg-panel px-2">
              SPEND <span className="text-gold">${totalCost.toFixed(4)}</span>
            </span>
            <button className="pbtn bg-panel text-ink" onClick={() => setCrt((v) => !v)} aria-pressed={crt}>
              CRT {crt ? "ON" : "OFF"}
            </button>
          </div>
        </header>

        {/* controls */}
        <div className="mb-4 flex flex-wrap items-center gap-3">
          <button className="pbtn bg-bear text-night" onClick={() => send("shock")} disabled={!state.connected || state.paused}>
            ⚡ SIMULATE MARKET SHOCK
          </button>
          <button className="pbtn bg-gold text-night" onClick={() => send("brief")} disabled={!state.connected || synthesizing}>
            {synthesizing ? "SYNTHESIZING…" : "📰 GENERATE MORNING BRIEF"}
          </button>
          <button className="pbtn bg-cyan text-night" onClick={() => send(state.paused ? "resume" : "pause")} disabled={!state.connected}>
            {state.paused ? "▶ RESUME FLOOR" : "❚❚ PAUSE FLOOR"}
          </button>
          <button className="pbtn bg-panel text-ink" onClick={() => setBriefOpen(true)} disabled={!state.brief}>
            LAST BRIEF
          </button>
          {lastSystem && <p className="text-[18px] text-dim">&gt; {lastSystem.message}</p>}
        </div>

        <div className="grid gap-4 lg:grid-cols-[minmax(0,1fr)_380px]">
          {/* floor + quotes */}
          <div className="min-w-0 space-y-4">
            <div className={`pixel-panel overflow-hidden ${crt ? "crt" : ""}`}>
              <TradingFloorCanvas
                desks={state.desks}
                quotes={state.quotes}
                paused={state.paused}
                selected={selected}
                onSelect={setSelected}
              />
            </div>
            <p className="text-[18px] text-dim">
              Click a desk to open its terminal, model, spend and system prompt.
              {state.settings &&
                ` Risk wakes on a ${state.settings.move_threshold_pct}% move in ${state.settings.move_window_min} min or a HIGH-impact headline. Brief auto-runs daily at ${String(state.settings.brief_hour).padStart(2, "0")}:00.`}
            </p>
            <Quotes quotes={state.quotes} source={state.priceSource} />
          </div>

          {/* side column */}
          <div className="min-w-0 space-y-4">
            <Alerts alerts={state.alerts} />
            <Headlines headlines={state.headlines} />
          </div>
        </div>
      </div>

      <DeskInspector desk={selected && state.desks ? state.desks[selected] : null} onClose={closeInspector} />
      <MorningBriefModal brief={state.brief} open={briefOpen} onClose={closeBrief} />
    </div>
  );
}

function Pill({ on, onText, offText }: { on: boolean; onText: string; offText: string }) {
  return <span className={`border-2 border-black px-2 ${on ? "bg-bull text-night" : "bg-edge text-ink"}`}>{on ? onText : offText}</span>;
}

function Quotes({ quotes, source }: { quotes: Quote[]; source: string }) {
  return (
    <section className="pixel-panel p-3">
      <h2 className="mb-2 font-pixel text-[11px] text-dim">CRYPTO DESK SCREENS</h2>
      {source === "simulated" && (
        <p className="mb-2 text-[17px] text-gold">CoinGecko and Binance are unreachable, so prices are a random-walk simulation.</p>
      )}
      <div className="overflow-x-auto">
        <table className="w-full min-w-[520px] text-left text-[20px]">
          <thead className="text-dim">
            <tr>
              <th className="py-1 font-normal">COIN</th>
              <th className="font-normal">PRICE</th>
              <th className="font-normal">15M</th>
              <th className="font-normal">1H</th>
              <th className="font-normal">24H</th>
            </tr>
          </thead>
          <tbody>
            {quotes.length === 0 && (
              <tr>
                <td colSpan={5} className="py-2 text-dim">
                  Waiting for the first price poll…
                </td>
              </tr>
            )}
            {quotes.map((q) => (
              <tr
                key={`${q.symbol}-${q.price}`}
                className={`border-t-2 border-black/40 ${q.tick > 0 ? "flash-up" : q.tick < 0 ? "flash-down" : ""}`}
              >
                <td className="py-1">
                  {q.symbol}
                  {q.shocked && <span className="ml-2 bg-bear px-1 text-[15px] text-night">DRILL</span>}
                </td>
                <td>${price(q.price)}</td>
                <td className={tone(q.move_15m)}>{pct(q.move_15m)}</td>
                <td className={tone(q.change_1h)}>{pct(q.change_1h)}</td>
                <td className={tone(q.change_24h)}>{pct(q.change_24h)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}

function Alerts({ alerts }: { alerts: Alert[] }) {
  return (
    <section className="pixel-panel p-3">
      <h2 className="mb-2 font-pixel text-[11px] text-dim">RISK RADAR</h2>
      {alerts.length === 0 && <p className="text-[18px] text-dim">Quiet tape. Risk Desk is sipping coffee.</p>}
      <ul className="term-scroll max-h-[300px] space-y-2 overflow-y-auto pr-1">
        {alerts.map((a) => (
          <li key={a.id} className="border-2 border-black bg-night/60 p-2">
            <div className="flex flex-wrap items-center gap-2">
              <span className={`px-1.5 font-pixel text-[9px] leading-5 ${SEV[a.severity] ?? "bg-edge"}`}>{a.severity}</span>
              <span className="text-[17px] text-cyan">{a.classification.replace(/_/g, " ")}</span>
              <span className="ml-auto text-[16px] text-dim">{ago(a.ts)}</span>
            </div>
            <p className="mt-1 text-[19px]">{a.memo}</p>
            <p className="text-[17px] text-dim">{a.reasoning}</p>
          </li>
        ))}
      </ul>
    </section>
  );
}

function Headlines({ headlines }: { headlines: Headline[] }) {
  return (
    <section className="pixel-panel p-3">
      <h2 className="mb-2 font-pixel text-[11px] text-dim">NEWS DESK WIRE</h2>
      {headlines.length === 0 && <p className="text-[18px] text-dim">No headlines filed yet. The News Desk polls RSS every minute.</p>}
      <ul className="term-scroll max-h-[520px] space-y-2 overflow-y-auto pr-1">
        {headlines.map((h) => {
          const col = h.sentiment === "BULLISH" ? "bg-bull" : h.sentiment === "BEARISH" ? "bg-bear" : "bg-edge text-ink";
          return (
            <li key={h.id} className="border-t-2 border-black/40 pt-2">
              <div className="flex flex-wrap items-center gap-1.5 text-[16px]">
                <span className={`px-1 text-night ${col}`}>
                  {h.sentiment === "BULLISH" ? "▲" : h.sentiment === "BEARISH" ? "▼" : "•"} {h.sentiment}
                </span>
                {h.tickers.map((t) => (
                  <span key={t} className="border border-edge px-1 text-cyan">
                    {t}
                  </span>
                ))}
                {h.impact !== "LOW" && <span className={`px-1 ${h.impact === "HIGH" ? "bg-coral text-night" : "text-gold"}`}>{h.impact}</span>}
                {h.simulated && <span className="bg-gold px-1 text-night">DRILL</span>}
                <span className="ml-auto text-dim">{ago(h.ts)}</span>
              </div>
              <p className="mt-1 text-[19px] leading-tight">{h.summary || h.title}</p>
              <p className="text-[16px] text-dim">
                {h.source}
                {h.link.startsWith("https://") && (
                  <>
                    {" · "}
                    <a className="text-cyan underline" href={h.link} target="_blank" rel="noreferrer">
                      source
                    </a>
                  </>
                )}
              </p>
            </li>
          );
        })}
      </ul>
    </section>
  );
}
