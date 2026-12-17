import { useEffect, useRef } from "react";
import type { DeskId, DeskState, Quote } from "../types";

/**
 * Procedural 16-bit trading floor.
 * Everything is drawn with fillRect at a logical 320x180 resolution and scaled 4x with smoothing off,
 * so the pixels stay crisp and text (VT323) can still be drawn sharply at the higher backing resolution.
 */

const W = 320;
const H = 180;
const S = 4;

type Pt = [number, number];
type Face = "back" | "front";

interface Props {
  desks: Record<DeskId, DeskState> | null;
  quotes: Quote[];
  paused: boolean;
  selected: DeskId | null;
  onSelect: (id: DeskId) => void;
}

interface DeskLayout {
  x: number;
  y: number;
  w: number;
  h: number;
  seat: Pt;
  shirt: string;
  hair: string;
  skin: string;
  face: Face;
}

const L: Record<DeskId, DeskLayout> = {
  news: { x: 30, y: 62, w: 64, h: 14, seat: [62, 90], shirt: "#4aa3ff", hair: "#3a2414", skin: "#f1c27d", face: "back" },
  crypto: { x: 122, y: 62, w: 64, h: 14, seat: [154, 90], shirt: "#ffb52e", hair: "#16121c", skin: "#b97a45", face: "back" },
  risk: { x: 30, y: 122, w: 64, h: 14, seat: [62, 150], shirt: "#ff5d73", hair: "#8a4416", skin: "#e0ac69", face: "back" },
  analyst: { x: 222, y: 96, w: 82, h: 18, seat: [263, 99], shirt: "#2b2d42", hair: "#cfcfd8", skin: "#f0c8a0", face: "front" },
};

// Risk Desk carries its memo over to the Analyst and back
const RISK_PATH: Pt[] = [
  [62, 160],
  [206, 160],
  [206, 126],
  [246, 126],
];

const KIND_COLOR: Record<string, string> = {
  bull: "#2fbf6e",
  bear: "#e8354f",
  alert: "#e8354f",
  warn: "#f0a500",
  neutral: "#1b1630",
};

interface Anim {
  px: number;
  py: number;
  path: Pt[];
  face: Face;
  seated: boolean;
  phase: number;
  status: string;
  mode: "seat" | "walkTo" | "atDest" | "walkBack";
  timer: number;
}

const modelShort = (m: string) => {
  const r = /claude-(\w+)-(\d+)-(\d+)/.exec(m);
  return r ? `${r[1].toUpperCase()} ${r[2]}.${r[3]}` : m.toUpperCase();
};

export default function TradingFloorCanvas({ desks, quotes, paused, selected, onSelect }: Props) {
  const ref = useRef<HTMLCanvasElement>(null);
  const live = useRef({ desks, quotes, paused, selected });
  const hist = useRef<Record<string, number[]>>({});
  const flash = useRef<Record<string, { dir: number; t: number }>>({});

  useEffect(() => {
    live.current = { desks, quotes, paused, selected };
  }, [desks, quotes, paused, selected]);

  useEffect(() => {
    const now = performance.now();
    for (const q of quotes) {
      const h = (hist.current[q.symbol] ??= []);
      if (h[h.length - 1] !== q.price) h.push(q.price);
      if (h.length > 40) h.shift();
      if (q.tick) flash.current[q.symbol] = { dir: q.tick, t: now };
    }
  }, [quotes]);

  useEffect(() => {
    const cv = ref.current!;
    const ctx = cv.getContext("2d")!;
    cv.width = W * S;
    cv.height = H * S;
    const floor = buildFloor();
    const towers = buildTowers();
    const anim = {} as Record<DeskId, Anim>;
    (Object.keys(L) as DeskId[]).forEach((id) => {
      const [x, y] = L[id].seat;
      anim[id] = { px: x, py: y, path: [], face: L[id].face, seated: true, phase: Math.random() * 10, status: "idle", mode: "seat", timer: 0 };
    });

    let raf = 0;
    let last = performance.now();
    let T = 0;

    const frame = (now: number) => {
      const dt = live.current.paused ? 0 : Math.min(0.1, (now - last) / 1000);
      last = now;
      T += dt;
      update(anim, dt, live.current.desks);
      draw(ctx, T, now, anim, floor, towers);
      raf = requestAnimationFrame(frame);
    };
    raf = requestAnimationFrame(frame);
    return () => cancelAnimationFrame(raf);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // ------------------------------------------------------------------ simulation
  function update(anim: Record<DeskId, Anim>, dt: number, ds: Record<DeskId, DeskState> | null) {
    (Object.keys(anim) as DeskId[]).forEach((id) => {
      const a = anim[id];
      const st = ds?.[id]?.status ?? "idle";
      a.phase += dt;
      if (st !== a.status) {
        a.status = st;
        if (id === "risk") {
          if (st === "memo" && a.mode === "seat") {
            a.mode = "walkTo";
            a.seated = false;
            a.path = RISK_PATH.map((p) => [...p] as Pt);
          } else if (st === "alert" && a.mode === "seat") {
            a.seated = false;
            a.face = "front";
          } else if (st === "idle" && a.mode === "seat") {
            a.seated = true;
          }
        }
      }
      if (id === "risk" && a.mode === "seat") {
        // idle risk manager leans back facing the floor with a coffee; turns to the screen otherwise
        a.face = st === "idle" || st === "alert" ? "front" : "back";
        a.seated = st !== "alert";
      }
      if (a.mode === "atDest") {
        a.timer -= dt;
        if (a.timer <= 0) {
          a.mode = "walkBack";
          a.path = [...RISK_PATH].reverse().slice(1).map((p) => [...p] as Pt);
          a.path.push([...L.risk.seat] as Pt);
        }
      }
      if (a.path.length) {
        const [tx, ty] = a.path[0];
        const dx = tx - a.px;
        const dy = ty - a.py;
        const d = Math.hypot(dx, dy);
        const step = 38 * dt;
        if (Math.abs(dy) > 0.5) a.face = dy < 0 ? "back" : "front";
        if (d <= step) {
          a.px = tx;
          a.py = ty;
          a.path.shift();
          if (!a.path.length) {
            if (a.mode === "walkTo") {
              a.mode = "atDest";
              a.timer = 3.5;
              a.face = "back";
            } else if (a.mode === "walkBack") {
              a.mode = "seat";
              a.seated = true;
            }
          }
        } else {
          a.px += (dx / d) * step;
          a.py += (dy / d) * step;
        }
      }
    });
  }

  // ------------------------------------------------------------------ drawing
  function draw(
    ctx: CanvasRenderingContext2D,
    T: number,
    now: number,
    anim: Record<DeskId, Anim>,
    floor: HTMLCanvasElement,
    towers: Tower[][],
  ) {
    const { desks: ds, quotes: qs, paused: isPaused, selected: sel } = live.current;
    ctx.setTransform(S, 0, 0, S, 0, 0);
    ctx.imageSmoothingEnabled = false;
    ctx.drawImage(floor, 0, 0, W, H);
    drawWindows(ctx, towers, T);
    drawTicker(ctx, qs, T);

    const items: { y: number; f: () => void }[] = [];
    items.push({ y: 40, f: () => plant(ctx, 10, 46) }, { y: 40, f: () => plant(ctx, 310, 46) });
    items.push({ y: 176, f: () => plant(ctx, 310, 176) }, { y: 133, f: () => coffeeMachine(ctx, 108, 133, T) });
    (Object.keys(L) as DeskId[]).forEach((id) => {
      const lay = L[id];
      const st = ds?.[id]?.status ?? "idle";
      items.push({ y: lay.y + lay.h, f: () => drawDesk(ctx, id, lay, st, T, now, qs, hist.current, flash.current) });
      const a = anim[id];
      items.push({ y: a.py, f: () => drawPerson(ctx, id, a, st) });
    });
    items.sort((p, q) => p.y - q.y).forEach((i) => i.f());

    // overlays: beacon, synth glow, labels, selection, bubbles
    if (ds?.risk && (ds.risk.status === "alert" || ds.risk.status === "memo")) beacon(ctx, L.risk.x + L.risk.w - 6, L.risk.y - 16, T);
    if (ds?.analyst?.status === "synthesizing") synthGlow(ctx, T);
    (Object.keys(L) as DeskId[]).forEach((id) => {
      const lay = L[id];
      const d = ds?.[id];
      const label = d ? `${d.name.toUpperCase()} · ${modelShort(d.model)}` : id.toUpperCase();
      const ly = id === "analyst" ? lay.y + lay.h + 3 : lay.seat[1] + 4;
      plate(ctx, lay.x + lay.w / 2, ly, label, d?.mode === "RULES");
      if (sel === id && Math.floor(T * 3) % 2 === 0) {
        ctx.strokeStyle = "#ffc94a";
        ctx.lineWidth = 1;
        ctx.setLineDash([2, 2]);
        ctx.strokeRect(lay.x - 4.5, lay.y - 16.5, lay.w + 9, ly - lay.y + 26);
        ctx.setLineDash([]);
      }
    });
    (Object.keys(L) as DeskId[]).forEach((id) => {
      const d = ds?.[id];
      if (!d?.bubble || (id === "analyst" && d.status === "synthesizing")) return;
      const a = anim[id];
      bubble(ctx, a.px, a.py - (a.seated && L[id].face === "front" && id === "analyst" ? 19 : 20), d.bubble, d.bubble_kind ?? "neutral");
    });

    if (isPaused) {
      ctx.fillStyle = "rgba(10,8,18,0.55)";
      ctx.fillRect(0, 0, W, H);
      ctx.font = "8px 'Press Start 2P'";
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      ctx.fillStyle = "#ffc94a";
      ctx.fillText("FLOOR PAUSED", W / 2, H / 2);
      ctx.textAlign = "start";
    }
    if (!ds) {
      ctx.fillStyle = "rgba(10,8,18,0.6)";
      ctx.fillRect(0, 0, W, H);
      ctx.font = "7px 'Press Start 2P'";
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      ctx.fillStyle = "#f4ead5";
      ctx.fillText("CONNECTING TO FLOOR…", W / 2, H / 2);
      ctx.textAlign = "start";
    }
  }

  // ------------------------------------------------------------------ input
  const hit = (e: React.MouseEvent<HTMLCanvasElement>): DeskId | null => {
    const r = e.currentTarget.getBoundingClientRect();
    const x = ((e.clientX - r.left) / r.width) * W;
    const y = ((e.clientY - r.top) / r.height) * H;
    for (const id of Object.keys(L) as DeskId[]) {
      const l = L[id];
      const bottom = id === "analyst" ? l.y + l.h + 10 : l.seat[1] + 10;
      if (x >= l.x - 4 && x <= l.x + l.w + 4 && y >= l.y - 22 && y <= bottom) return id;
    }
    return null;
  };

  return (
    <canvas
      ref={ref}
      role="img"
      aria-label="Pixel-art trading floor with the News, Crypto, Risk and Analyst desks. Click a desk to inspect it."
      className="block w-full h-auto cursor-default"
      style={{ imageRendering: "pixelated", aspectRatio: `${W} / ${H}` }}
      onMouseMove={(e) => {
        e.currentTarget.style.cursor = hit(e) ? "pointer" : "default";
      }}
      onClick={(e) => {
        const id = hit(e);
        if (id) onSelect(id);
      }}
    />
  );
}

// ====================================================================== static art
type Tower = { x: number; w: number; h: number };

function buildFloor(): HTMLCanvasElement {
  const c = document.createElement("canvas");
  c.width = W;
  c.height = H;
  const g = c.getContext("2d")!;
  const R = (col: string, x: number, y: number, w: number, h: number) => {
    g.fillStyle = col;
    g.fillRect(x, y, w, h);
  };
  // wall
  R("#352a4f", 0, 0, W, 36);
  for (let x = 0; x < W; x += 20) R("#3d3159", x, 0, 1, 34);
  R("#241c38", 0, 34, W, 3);
  // floor tiles
  for (let y = 37; y < H; y += 8)
    for (let x = 0; x < W; x += 8) R(((x + y - 37) / 8) % 2 ? "#2b2440" : "#272039", x, y, 8, 8);
  // carpet runner
  R("#4a2a3a", 104, 37, 14, H - 37);
  R("#5b3448", 104, 37, 1, H - 37);
  R("#5b3448", 117, 37, 1, H - 37);
  // executive rug
  R("#3b2a5c", 214, 84, 98, 54);
  R("#4b3872", 216, 86, 94, 50);
  R("#3b2a5c", 218, 88, 90, 46);
  // ticker board frame
  R("#0a0812", 90, 3, 140, 21);
  R("#2a2340", 91, 4, 138, 19);
  R("#06040b", 92, 5, 136, 17);
  return c;
}

function buildTowers(): Tower[][] {
  return [6, 238].map((ox) => {
    const out: Tower[] = [];
    let x = 0;
    while (x < 76) {
      const w = 5 + Math.floor(Math.random() * 8);
      out.push({ x: ox + x, w: Math.min(w, 76 - x), h: 7 + Math.floor(Math.random() * 17) });
      x += w + 1;
    }
    return out;
  });
}

function R(g: CanvasRenderingContext2D, col: string, x: number, y: number, w: number, h: number) {
  g.fillStyle = col;
  g.fillRect(Math.round(x), Math.round(y), w, h);
}

function drawWindows(g: CanvasRenderingContext2D, towers: Tower[][], T: number) {
  [6, 238].forEach((ox, i) => {
    R(g, "#0a0812", ox - 2, 3, 80, 30);
    R(g, "#1f2b57", ox, 5, 76, 26);
    R(g, "#2b3a70", ox, 19, 76, 12);
    if (i === 1) R(g, "#fff3c4", ox + 62, 8, 4, 4);
    towers[i].forEach((b, j) => {
      R(g, "#120d20", b.x, 31 - b.h, b.w, b.h);
      for (let y = 33 - b.h; y < 30; y += 3)
        for (let x = b.x + 1; x < b.x + b.w - 1; x += 2)
          if ((x * 7 + y * 13 + j * 5 + Math.floor(T / 1.7)) % 9 < 3) R(g, "#ffd36b", x, y, 1, 1);
    });
    R(g, "#0a0812", ox + 37, 5, 2, 26);
  });
}

function fmtPrice(p: number) {
  return p >= 1000 ? p.toLocaleString("en-US", { maximumFractionDigits: 0 }) : p >= 1 ? p.toFixed(2) : p.toFixed(4);
}

function drawTicker(g: CanvasRenderingContext2D, qs: Quote[], T: number) {
  g.save();
  g.beginPath();
  g.rect(92, 5, 136, 17);
  g.clip();
  g.font = "10px VT323";
  g.textBaseline = "middle";
  if (!qs.length) {
    g.fillStyle = "#ffc94a";
    g.fillText("WAITING FOR PRICES…", 98, 14);
    g.restore();
    return;
  }
  const segs = qs.map((q) => {
    const c = q.change_24h ?? 0;
    return { a: `${q.symbol} ${fmtPrice(q.price)} `, b: `${c >= 0 ? "▲" : "▼"}${Math.abs(c).toFixed(2)}%   `, up: c >= 0 };
  });
  const widths = segs.map((s) => g.measureText(s.a).width + g.measureText(s.b).width);
  const total = widths.reduce((a, b) => a + b, 0);
  let x = 228 - ((T * 22) % total);
  for (let rep = 0; rep < 3; rep++) {
    segs.forEach((s, i) => {
      g.fillStyle = "#ffe9b8";
      g.fillText(s.a, x, 14);
      const wa = g.measureText(s.a).width;
      g.fillStyle = s.up ? "#46e08b" : "#ff4f6a";
      g.fillText(s.b, x + wa, 14);
      x += widths[i];
    });
  }
  g.restore();
}

function monitor(g: CanvasRenderingContext2D, x: number, y: number, w: number, h: number, bg: string) {
  R(g, "#0e0b16", x, y, w, h);
  R(g, bg, x + 1, y + 1, w - 2, h - 2);
  R(g, "#2a2236", x + w / 2 - 1, y + h, 2, 2);
}

function spark(g: CanvasRenderingContext2D, data: number[] | undefined, x: number, y: number, w: number, h: number) {
  if (!data || data.length < 2) return;
  const s = data.slice(-w);
  const lo = Math.min(...s);
  const hi = Math.max(...s);
  const col = s[s.length - 1] >= s[0] ? "#46e08b" : "#ff4f6a";
  s.forEach((v, i) => R(g, col, x + i, y + h - 1 - Math.round(((v - lo) / (hi - lo || 1)) * (h - 1)), 1, 1));
}

function drawDesk(
  g: CanvasRenderingContext2D,
  id: DeskId,
  l: DeskLayout,
  st: string,
  T: number,
  now: number,
  qs: Quote[],
  hist: Record<string, number[]>,
  flash: Record<string, { dir: number; t: number }>,
) {
  const { x, y, w, h } = l;
  R(g, "rgba(0,0,0,0.3)", x - 1, y + h - 1, w + 2, 3);
  if (id === "analyst") {
    // executive desk
    R(g, "#6e4330", x, y, w, 5);
    R(g, "#55331f", x, y + 5, w, h - 5);
    R(g, "#3f2416", x, y + h - 1, w, 1);
    R(g, "#d9b45a", x + w / 2 - 9, y + 9, 18, 4); // nameplate
    R(g, "#0e0b16", x + 6, y - 12, 22, 13); // monitor back (faces the analyst)
    R(g, "#241d30", x + 7, y - 11, 20, 11);
    if (st === "synthesizing") R(g, `rgba(255,201,74,${0.25 + 0.2 * Math.sin(T * 6)})`, x + 4, y - 14, 26, 17);
    R(g, "#2a2236", x + 16, y + 1, 2, 2);
    // banker's lamp
    R(g, "#c9a24a", x + w - 12, y - 2, 1, 4);
    R(g, "#1f7a4c", x + w - 16, y - 5, 9, 3);
    R(g, "rgba(255,233,160,0.25)", x + w - 18, y - 2, 13, 3);
    // papers
    R(g, "#efe6d2", x + 34, y + 1, 8, 3);
    R(g, "#e2d7bf", x + 36, y, 8, 3);
    return;
  }
  // monitors
  if (id === "news") {
    [0, 1].forEach((k) => {
      const mx = x + 10 + k * 26;
      monitor(g, mx, y - 12, 18, 12, "#0f2f57");
      for (let i = 0; i < 4; i++) R(g, "#cfe8ff", mx + 2, y - 10 + i * 2, 3 + ((i * 5 + Math.floor(T * (st === "idle" ? 1 : 6)) + k * 3) % 11), 1);
    });
  } else if (id === "crypto") {
    ["BTC", "ETH"].forEach((sym, k) => {
      const mx = x + 10 + k * 26;
      const fl = flash[sym];
      const f = fl && now - fl.t < 650 ? fl.dir : 0;
      monitor(g, mx, y - 12, 18, 12, f > 0 ? "#0f4a2a" : f < 0 ? "#5a1220" : "#08160f");
      spark(g, hist[sym], mx + 2, y - 10, 14, 8);
    });
  } else if (id === "risk") {
    const hot = st === "alert" || st === "memo";
    monitor(g, x + 22, y - 13, 22, 13, hot && Math.floor(T * 4) % 2 ? "#5a1220" : "#1a0b12");
    const worst = Math.max(0, ...qs.map((q) => Math.abs(q.move_15m ?? 0)));
    const bar = Math.max(1, Math.min(18, Math.round((worst / 2.5) * 12)));
    R(g, worst > 2.5 ? "#ff4f6a" : worst > 1.2 ? "#ffc94a" : "#46e08b", x + 24, y - 8, bar, 3);
    R(g, "#3a3048", x + 24, y - 4, 18, 1);
  }
  // desk body
  R(g, "#9a6844", x, y, w, 4);
  R(g, "#7a4e33", x, y + 4, w, h - 4);
  R(g, "#5f3b27", x, y + h - 1, w, 1);
  R(g, "#1c1726", x + w / 2 - 7, y + 1, 14, 2); // keyboard
  R(g, "#efe6d2", x + w - 12, y, 3, 2);
}

function drawPerson(g: CanvasRenderingContext2D, id: DeskId, a: Anim, st: string) {
  const l = L[id];
  const x = Math.round(a.px);
  const y = Math.round(a.py);
  const walking = a.path.length > 0;
  const k = walking ? Math.floor(a.phase * 8) % 2 : 0;
  const face = a.face;
  const pants = id === "analyst" ? "#1c1d2c" : "#2a2340";
  const chair = "#1a1424";
  R(g, "rgba(0,0,0,0.3)", x - 4, y - 1, 9, 2);
  if (a.seated && face === "front" && id !== "analyst") R(g, chair, x - 5, y - 13, 10, 10); // chair back behind
  if (!a.seated) {
    R(g, pants, x - 3, y - 4, 2, k ? 3 : 4);
    R(g, pants, x + 1, y - 4, 2, k ? 4 : 3);
  }
  // body
  R(g, l.shirt, x - 4, y - 11, 8, 7);
  // arms
  const fast = (id === "news" && (st === "typing" || st === "fetching")) || (id === "analyst" && st === "synthesizing") || (id === "crypto" && st === "analyzing");
  const typing = a.seated && face === "back" && st !== "idle";
  const ta = typing ? Math.floor(a.phase * (fast ? 16 : 4)) % 2 : 0;
  const wave = id === "risk" && st === "alert" && !a.seated ? Math.floor(a.phase * 6) % 2 : -1;
  if (wave >= 0) {
    R(g, l.shirt, x - 6, y - 16 + wave, 2, 6);
    R(g, l.shirt, x + 4, y - 16 + (1 - wave), 2, 6);
  } else {
    R(g, l.shirt, x - 5, y - 11 - ta, 1, 5);
    R(g, l.shirt, x + 4, y - 11 - (typing ? 1 - ta : 0), 1, 5);
    R(g, "rgba(0,0,0,0.25)", x - 5, y - 11 - ta, 1, 5);
    R(g, "rgba(0,0,0,0.25)", x + 4, y - 11, 1, 5);
  }
  // head
  const bob = id === "crypto" && st === "watching" ? (Math.floor(a.phase / 1.6) % 2 ? 1 : -1) : 0;
  const hx = x - 3 + (face === "back" ? bob : 0);
  R(g, l.skin, hx, y - 17, 6, 6);
  if (face === "back") R(g, l.hair, hx, y - 17, 6, 5);
  else {
    R(g, l.hair, hx, y - 17, 6, 2);
    R(g, l.hair, hx, y - 15, 1, 2);
    R(g, l.hair, hx + 5, y - 15, 1, 2);
    R(g, "#1b1630", hx + 1, y - 14, 1, 1);
    R(g, "#1b1630", hx + 4, y - 14, 1, 1);
    if (id === "risk" && st === "alert") R(g, "#1b1630", hx + 2, y - 12, 2, 1); // open mouth
  }
  if (id === "analyst" && face === "front") {
    R(g, "#e03a3a", x - 1, y - 11, 2, 4); // tie
    R(g, "#f4ead5", x - 2, y - 11, 1, 1);
    R(g, "#f4ead5", x + 1, y - 11, 1, 1);
  }
  // risk desk: coffee when idle, memo paper when walking
  if (id === "risk") {
    if (st === "idle" && face === "front" && a.seated) {
      const sip = a.phase % 5 < 1.1;
      const mx = sip ? x + 1 : x + 5;
      const my = sip ? y - 13 : y - 9;
      R(g, "#f4ead5", mx, my, 3, 3);
      R(g, "#6b3e22", mx, my, 3, 1);
      if (!sip)
        for (let i = 0; i < 2; i++) {
          const sy = my - 2 - ((a.phase * 4 + i * 2) % 4);
          R(g, "rgba(244,234,213,0.6)", mx + 1 + (Math.floor(a.phase * 3 + i) % 2), sy, 1, 1);
        }
    }
    if (a.mode !== "seat") R(g, "#fdfaf0", x + 3, y - 10, 4, 5);
  }
  if (a.seated && face === "back") {
    R(g, chair, x - 4, y - 6, 8, 6);
    R(g, "#120c18", x - 1, y, 2, 2);
  }
}

function plant(g: CanvasRenderingContext2D, x: number, y: number) {
  R(g, "rgba(0,0,0,0.3)", x - 4, y - 1, 9, 2);
  R(g, "#a4522f", x - 3, y - 6, 6, 6);
  R(g, "#2f8f4e", x - 4, y - 14, 8, 8);
  R(g, "#3fae63", x - 2, y - 17, 4, 5);
  R(g, "#2f8f4e", x - 6, y - 11, 3, 3);
  R(g, "#2f8f4e", x + 3, y - 12, 3, 3);
}

function coffeeMachine(g: CanvasRenderingContext2D, x: number, y: number, T: number) {
  R(g, "rgba(0,0,0,0.3)", x - 1, y - 1, 12, 2);
  R(g, "#3a3346", x, y - 14, 10, 14);
  R(g, "#544a66", x + 1, y - 13, 8, 4);
  R(g, Math.floor(T * 2) % 2 ? "#46e08b" : "#1f6b40", x + 7, y - 12, 1, 1);
  R(g, "#1a1424", x + 2, y - 7, 6, 4);
  R(g, "#f4ead5", x + 4, y - 5, 2, 2);
}

function beacon(g: CanvasRenderingContext2D, x: number, y: number, T: number) {
  const on = Math.floor(T * 5) % 2 === 0;
  R(g, "#2a2236", x, y + 4, 2, 6);
  R(g, on ? "#ff2d4a" : "#7a1020", x - 2, y, 6, 5);
  R(g, "#ffd0d6", x - 1, y + 1, 1, 1);
  if (on) {
    g.fillStyle = "rgba(255,45,74,0.22)";
    g.beginPath();
    g.arc(x + 1, y + 2, 14, 0, Math.PI * 2);
    g.fill();
  }
}

function synthGlow(g: CanvasRenderingContext2D, T: number) {
  const l = L.analyst;
  const a = 0.55 + 0.45 * Math.sin(T * 5);
  g.save();
  g.font = "6px 'Press Start 2P'";
  g.textAlign = "center";
  g.textBaseline = "middle";
  g.shadowColor = "#ffc94a";
  g.shadowBlur = 10 * S * a;
  g.fillStyle = `rgba(255,214,110,${0.6 + 0.4 * a})`;
  const dots = ".".repeat(1 + (Math.floor(T * 3) % 3));
  g.fillText(`SYNTHESIZING BRIEF${dots}`, Math.min(W - 70, l.x + l.w / 2), l.y - 30);
  g.restore();
}

function plate(g: CanvasRenderingContext2D, cx: number, y: number, text: string, rules: boolean) {
  g.font = "7px VT323";
  g.textBaseline = "top";
  const w = Math.ceil(g.measureText(text).width) + 6;
  const x = Math.max(1, Math.min(W - w - 1, Math.round(cx - w / 2)));
  R(g, "rgba(10,8,18,0.78)", x, y, w, 8);
  g.fillStyle = rules ? "#a99fbd" : "#f4ead5";
  g.fillText(text, x + 3, y + 1);
}

function wrap(g: CanvasRenderingContext2D, text: string, maxW: number, maxLines: number) {
  const words = text.split(/\s+/);
  const lines: string[] = [];
  let cur = "";
  for (const w of words) {
    const t = cur ? `${cur} ${w}` : w;
    if (g.measureText(t).width > maxW && cur) {
      lines.push(cur);
      cur = w;
    } else cur = t;
  }
  if (cur) lines.push(cur);
  if (lines.length > maxLines) {
    const out = lines.slice(0, maxLines);
    let last = out[maxLines - 1];
    while (g.measureText(`${last}…`).width > maxW && last.length) last = last.slice(0, -1);
    out[maxLines - 1] = `${last}…`;
    return out;
  }
  return lines;
}

function bubble(g: CanvasRenderingContext2D, x: number, y: number, text: string, kind: string) {
  g.font = "7px VT323";
  g.textBaseline = "top";
  const lines = wrap(g, text, 92, 3);
  const tw = Math.max(...lines.map((l) => g.measureText(l).width));
  const w = Math.ceil(tw) + 8;
  const h = lines.length * 7 + 4;
  const bx = Math.max(2, Math.min(W - w - 2, Math.round(x - w / 2)));
  const by = Math.max(2, Math.round(y - h - 3));
  const border = KIND_COLOR[kind] ?? KIND_COLOR.neutral;
  R(g, border, bx - 1, by - 1, w + 2, h + 2);
  R(g, "#fff6e3", bx, by, w, h);
  R(g, border, bx + 2, by + 2, 2, h - 4); // colour stripe
  const tx = Math.max(bx + 3, Math.min(bx + w - 4, Math.round(x)));
  R(g, border, tx - 1, by + h + 1, 3, 1);
  R(g, border, tx, by + h + 2, 1, 1);
  g.fillStyle = "#1b1630";
  lines.forEach((l, i) => g.fillText(l, bx + 6, by + 2 + i * 7));
}
