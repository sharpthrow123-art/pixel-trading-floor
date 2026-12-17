import { useCallback, useEffect, useReducer, useRef } from "react";
import type { Alert, Brief, DeskId, DeskState, FloorState, Headline, LogEntry, Quote, Settings } from "./types";

type Msg =
  | {
      type: "snapshot";
      paused: boolean;
      ai_enabled: boolean;
      price_source: string;
      next_brief_at: string | null;
      desks: Record<DeskId, DeskState>;
      quotes: Quote[];
      headlines: Headline[];
      alerts: Alert[];
      brief: Brief | null;
      settings: Settings;
    }
  | { type: "desk"; desk: DeskId; status: string; bubble: string | null; bubble_kind: string | null; since: number }
  | ({ type: "log" } & LogEntry)
  | { type: "prices"; ts: number; source: string; quotes: Quote[] }
  | { type: "headline"; headline: Headline }
  | { type: "alert"; alert: Alert }
  | { type: "brief"; brief: Brief }
  | { type: "stats"; desks: Record<DeskId, DeskState["stats"]> }
  | { type: "floor"; paused: boolean }
  | { type: "pong" };

type Action = { kind: "msg"; msg: Msg } | { kind: "conn"; connected: boolean };

const initial: FloorState = {
  connected: false,
  paused: false,
  aiEnabled: false,
  priceSource: "connecting",
  nextBriefAt: null,
  desks: null,
  quotes: [],
  headlines: [],
  alerts: [],
  brief: null,
  briefSeq: 0,
  systemLogs: [],
  settings: null,
  priceTs: 0,
};

const MAX_LOGS = 200;

function reducer(s: FloorState, a: Action): FloorState {
  if (a.kind === "conn") return { ...s, connected: a.connected };
  const m = a.msg;
  switch (m.type) {
    case "snapshot":
      return {
        ...s,
        paused: m.paused,
        aiEnabled: m.ai_enabled,
        priceSource: m.price_source,
        nextBriefAt: m.next_brief_at,
        desks: m.desks,
        quotes: m.quotes,
        headlines: m.headlines,
        alerts: m.alerts,
        brief: m.brief,
        settings: m.settings,
      };
    case "desk":
      if (!s.desks || !s.desks[m.desk]) return s;
      return {
        ...s,
        desks: {
          ...s.desks,
          [m.desk]: { ...s.desks[m.desk], status: m.status, bubble: m.bubble, bubble_kind: m.bubble_kind, since: m.since },
        },
      };
    case "log": {
      const entry: LogEntry = { desk: m.desk, level: m.level, message: m.message, ts: m.ts };
      if (s.desks && m.desk in s.desks) {
        const d = s.desks[m.desk as DeskId];
        return { ...s, desks: { ...s.desks, [m.desk]: { ...d, logs: [...d.logs, entry].slice(-MAX_LOGS) } } };
      }
      return { ...s, systemLogs: [...s.systemLogs, entry].slice(-50) };
    }
    case "prices":
      return { ...s, quotes: m.quotes, priceSource: m.source, priceTs: m.ts };
    case "headline":
      return { ...s, headlines: [m.headline, ...s.headlines.filter((h) => h.id !== m.headline.id)].slice(0, 60) };
    case "alert":
      return { ...s, alerts: [m.alert, ...s.alerts].slice(0, 30) };
    case "brief":
      return { ...s, brief: m.brief, briefSeq: s.briefSeq + 1 };
    case "stats": {
      if (!s.desks) return s;
      const desks = { ...s.desks };
      for (const id of Object.keys(m.desks) as DeskId[]) {
        if (desks[id]) desks[id] = { ...desks[id], stats: m.desks[id] };
      }
      return { ...s, desks };
    }
    case "floor":
      return { ...s, paused: m.paused };
    default:
      return s;
  }
}

/** Connects to the backend WebSocket, keeps floor state, reconnects with backoff. */
export function useFloor() {
  const [state, dispatch] = useReducer(reducer, initial);
  const wsRef = useRef<WebSocket | null>(null);

  useEffect(() => {
    let stopped = false;
    let retry = 0;
    let timer: ReturnType<typeof setTimeout> | undefined;

    const connect = () => {
      const proto = location.protocol === "https:" ? "wss" : "ws";
      const ws = new WebSocket(`${proto}://${location.host}/ws`);
      wsRef.current = ws;
      ws.onopen = () => {
        retry = 0;
        dispatch({ kind: "conn", connected: true });
      };
      ws.onmessage = (ev) => {
        try {
          dispatch({ kind: "msg", msg: JSON.parse(ev.data) as Msg });
        } catch {
          /* ignore malformed frames */
        }
      };
      ws.onclose = () => {
        dispatch({ kind: "conn", connected: false });
        if (stopped) return;
        retry = Math.min(retry + 1, 6);
        timer = setTimeout(connect, 500 * 2 ** retry);
      };
      ws.onerror = () => ws.close();
    };
    connect();
    return () => {
      stopped = true;
      clearTimeout(timer);
      wsRef.current?.close();
    };
  }, []);

  const send = useCallback((action: "shock" | "brief" | "pause" | "resume") => {
    const ws = wsRef.current;
    if (ws && ws.readyState === WebSocket.OPEN) {
      ws.send(JSON.stringify({ action }));
    } else {
      const path = { shock: "/api/shock", brief: "/api/brief", pause: "/api/pause", resume: "/api/resume" }[action];
      fetch(path, { method: "POST" }).catch(() => undefined);
    }
  }, []);

  return { state, send };
}
