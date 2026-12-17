import { useEffect, useRef, useState } from "react";
import type { DeskState } from "../types";

interface Props {
  desk: DeskState | null;
  onClose: () => void;
}

const MODEL_STYLE: Record<string, string> = {
  haiku: "bg-cyan text-night",
  sonnet: "bg-gold text-night",
  opus: "bg-plum text-night",
};

const LEVEL_STYLE: Record<string, string> = {
  error: "text-bear",
  warn: "text-gold",
  alert: "text-bear",
  callout: "text-gold",
  headline: "text-cyan",
  info: "text-bull",
};

const fmtTime = (ts: number) => new Date(ts * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
const fmtNum = (n: number) => n.toLocaleString("en-US");

export function modelFamily(model: string): string {
  return (/claude-(\w+)-/.exec(model)?.[1] ?? "").toLowerCase();
}

export function prettyModel(model: string): string {
  const m = /claude-(\w+)-(\d+)-(\d+)/.exec(model);
  return m ? `Claude ${m[1][0].toUpperCase()}${m[1].slice(1)} ${m[2]}.${m[3]}` : model;
}

/** Side drawer: live terminal log, model badge, token/cost tracker and the desk's system prompt. */
export default function DeskInspector({ desk, onClose }: Props) {
  const logRef = useRef<HTMLDivElement>(null);
  const [showPrompt, setShowPrompt] = useState(false);
  const open = desk !== null;

  useEffect(() => {
    const el = logRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [desk?.logs.length, desk?.id]);

  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, onClose]);

  useEffect(() => setShowPrompt(false), [desk?.id]);

  const s = desk?.stats;
  const fam = desk ? modelFamily(desk.model) : "";

  return (
    <>
      <div
        className={`fixed inset-0 z-30 bg-black/50 transition-opacity ${open ? "opacity-100" : "pointer-events-none opacity-0"}`}
        onClick={onClose}
        aria-hidden
      />
      <aside
        className={`pixel-panel fixed right-0 top-0 z-40 flex h-full w-full max-w-[460px] flex-col transition-transform duration-200 ${
          open ? "translate-x-0" : "translate-x-full"
        }`}
        aria-label="Desk inspector"
        aria-hidden={!open}
      >
        {desk && s && (
          <>
            <header className="flex items-start justify-between gap-3 border-b-4 border-black/60 p-4">
              <div>
                <h2 className="font-pixel text-sm leading-relaxed">{desk.name.toUpperCase()}</h2>
                <div className="mt-2 flex flex-wrap items-center gap-2">
                  <span className={`px-2 py-0.5 font-pixel text-[9px] ${MODEL_STYLE[fam] ?? "bg-ink text-night"}`}>{prettyModel(desk.model)}</span>
                  <span className={`px-2 py-0.5 font-pixel text-[9px] ${desk.mode === "CLAUDE" ? "bg-bull text-night" : "bg-edge text-ink"}`}>
                    {desk.mode === "CLAUDE" ? "LIVE AGENT" : "RULES MODE"}
                  </span>
                  <span className="text-dim">status: <span className="text-ink">{desk.status}</span></span>
                </div>
              </div>
              <button className="pbtn bg-panel text-ink" onClick={onClose} aria-label="Close inspector">
                X
              </button>
            </header>

            <section className="grid grid-cols-3 gap-2 border-b-4 border-black/60 p-4 text-center">
              <Stat label="calls" value={fmtNum(s.calls)} />
              <Stat label="in tok" value={fmtNum(s.input_tokens)} />
              <Stat label="out tok" value={fmtNum(s.output_tokens)} />
              <Stat label="cache read" value={fmtNum(s.cache_read_tokens)} />
              <Stat label="cache write" value={fmtNum(s.cache_write_tokens)} />
              <Stat label="cost" value={`$${s.cost_usd.toFixed(4)}`} accent />
              {s.errors > 0 && <p className="col-span-3 text-bear">{s.errors} failed call(s): the desk fell back to rules for those.</p>}
            </section>

            <section className="flex min-h-0 flex-1 flex-col p-4">
              <h3 className="mb-2 font-pixel text-[10px] text-dim">LIVE TERMINAL</h3>
              <div ref={logRef} className="term-scroll min-h-0 flex-1 overflow-y-auto border-2 border-black bg-[#07060c] p-3 text-[18px]">
                {desk.logs.length === 0 && <p className="text-dim">&gt; waiting for activity<span className="blink">_</span></p>}
                {desk.logs.map((l, i) => (
                  <p key={`${l.ts}-${i}`} className="break-words">
                    <span className="text-dim">[{fmtTime(l.ts)}]</span>{" "}
                    <span className={LEVEL_STYLE[l.level] ?? "text-ink"}>{l.level.toUpperCase()}</span> {l.message}
                  </p>
                ))}
              </div>
            </section>

            <section className="border-t-4 border-black/60 p-4">
              <button className="pbtn w-full bg-panel text-ink" onClick={() => setShowPrompt((v) => !v)} aria-expanded={showPrompt}>
                {showPrompt ? "HIDE SYSTEM PROMPT" : "SHOW SYSTEM PROMPT"}
              </button>
              {showPrompt && (
                <pre className="term-scroll mt-3 max-h-[40vh] overflow-y-auto whitespace-pre-wrap border-2 border-black bg-[#07060c] p-3 text-[17px] text-dim">
                  {desk.system_prompt}
                </pre>
              )}
            </section>
          </>
        )}
      </aside>
    </>
  );
}

function Stat({ label, value, accent }: { label: string; value: string; accent?: boolean }) {
  return (
    <div className="border-2 border-black bg-night/60 px-2 py-1">
      <div className={`text-[22px] ${accent ? "text-gold" : "text-ink"}`}>{value}</div>
      <div className="text-[15px] text-dim">{label}</div>
    </div>
  );
}
