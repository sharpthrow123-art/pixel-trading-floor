import { useEffect, useState, type ReactNode } from "react";
import type { Brief } from "../types";
import { prettyModel } from "./DeskInspector";

interface Props {
  brief: Brief | null;
  open: boolean;
  onClose: () => void;
}

/** Minimal, safe Markdown: ## headings, - bullets, **bold**, _italic_. No HTML is ever injected. */
function inline(text: string): ReactNode[] {
  return text.split(/(\*\*[^*]+\*\*|_[^_]+_)/g).map((part, i) => {
    if (part.startsWith("**") && part.endsWith("**")) return <strong key={i} className="text-[#7a1020]">{part.slice(2, -2)}</strong>;
    if (part.length > 2 && part.startsWith("_") && part.endsWith("_")) return <em key={i}>{part.slice(1, -1)}</em>;
    return part;
  });
}

function render(md: string): ReactNode[] {
  const out: ReactNode[] = [];
  let bullets: string[] = [];
  const flush = () => {
    if (bullets.length) {
      out.push(
        <ul key={`ul-${out.length}`} className="mb-3 list-none space-y-1 pl-0">
          {bullets.map((b, i) => (
            <li key={i} className="flex gap-2">
              <span aria-hidden>▪</span>
              <span>{inline(b)}</span>
            </li>
          ))}
        </ul>,
      );
      bullets = [];
    }
  };
  for (const raw of md.split("\n")) {
    const line = raw.trimEnd();
    if (/^#{1,3}\s/.test(line)) {
      flush();
      out.push(
        <h3 key={`h-${out.length}`} className="mb-2 mt-4 border-b-2 border-[#1b1630] pb-1 font-pixel text-[11px] uppercase leading-relaxed">
          {line.replace(/^#{1,3}\s+/, "")}
        </h3>,
      );
    } else if (/^\s*[-*]\s+/.test(line)) {
      bullets.push(line.replace(/^\s*[-*]\s+/, ""));
    } else if (line.trim() === "") {
      flush();
    } else {
      flush();
      out.push(
        <p key={`p-${out.length}`} className="mb-3">
          {inline(line)}
        </p>,
      );
    }
  }
  flush();
  return out;
}

export default function MorningBriefModal({ brief, open, onClose }: Props) {
  const [copied, setCopied] = useState(false);

  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, onClose]);

  if (!open || !brief) return null;
  const date = new Date(brief.ts * 1000);

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(brief.content);
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
    } catch {
      /* clipboard blocked */
    }
  };

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 p-3" onClick={onClose}>
      <article
        role="dialog"
        aria-modal="true"
        aria-label="Morning Brief"
        className="relative max-h-[92vh] w-full max-w-2xl overflow-y-auto border-4 border-black bg-[#f3ead2] text-[#1b1630] shadow-[8px_8px_0_#000]"
        onClick={(e) => e.stopPropagation()}
      >
        <header className="border-b-4 border-double border-[#1b1630] px-6 pb-3 pt-5 text-center">
          <p className="font-pixel text-[9px] tracking-wider">PIXEL CAPITAL · TRADING FLOOR</p>
          <h2 className="my-2 font-pixel text-lg leading-relaxed sm:text-2xl">THE MORNING BRIEF</h2>
          <p className="text-[18px]">
            {date.toLocaleDateString([], { weekday: "long", day: "numeric", month: "long", year: "numeric" })} ·{" "}
            {date.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })} · by the Analyst Desk ({brief.model === "rules-template" ? "rules template" : prettyModel(brief.model)})
          </p>
        </header>
        <div className="px-6 py-4 text-[21px] leading-snug">{render(brief.content)}</div>
        <footer className="sticky bottom-0 flex justify-end gap-3 border-t-4 border-[#1b1630] bg-[#e9dfc3] px-6 py-3">
          <button className="pbtn bg-[#1b1630] text-ink" onClick={copy}>
            {copied ? "COPIED" : "COPY"}
          </button>
          <button className="pbtn bg-coral text-night" onClick={onClose}>
            CLOSE
          </button>
        </footer>
      </article>
    </div>
  );
}
