export type DeskId = "news" | "crypto" | "risk" | "analyst";
export const DESK_IDS: DeskId[] = ["news", "crypto", "risk", "analyst"];

export interface DeskStats {
  calls: number;
  errors: number;
  input_tokens: number;
  output_tokens: number;
  cache_read_tokens: number;
  cache_write_tokens: number;
  cost_usd: number;
}

export interface LogEntry {
  desk: string;
  level: string;
  message: string;
  ts: number;
}

export interface DeskState {
  id: DeskId;
  name: string;
  model: string;
  system_prompt: string;
  stats: DeskStats;
  mode: "CLAUDE" | "RULES";
  status: string;
  bubble: string | null;
  bubble_kind: string | null;
  since: number;
  logs: LogEntry[];
}

export interface Quote {
  symbol: string;
  price: number;
  change_1h: number | null;
  change_24h: number | null;
  move_15m: number | null;
  volume_24h: number | null;
  tick: number;
  shocked: boolean;
}

export interface Headline {
  id: number;
  guid: string;
  title: string;
  link: string;
  source: string;
  published: string;
  tickers: string[];
  sentiment: string;
  impact: string;
  summary: string;
  simulated: boolean;
  ts: number;
}

export interface Alert {
  id: number;
  symbol: string | null;
  trigger: string;
  move_pct: number | null;
  severity: string;
  classification: string;
  reasoning: string;
  memo: string;
  ts: number;
}

export interface Brief {
  id: number;
  content: string;
  model: string;
  ts: number;
}

export interface Settings {
  move_threshold_pct: number;
  move_window_min: number;
  price_poll_s: number;
  news_poll_s: number;
  brief_hour: number;
}

export interface FloorState {
  connected: boolean;
  paused: boolean;
  aiEnabled: boolean;
  priceSource: string;
  nextBriefAt: string | null;
  desks: Record<DeskId, DeskState> | null;
  quotes: Quote[];
  headlines: Headline[];
  alerts: Alert[];
  brief: Brief | null;
  briefSeq: number;
  systemLogs: LogEntry[];
  settings: Settings | null;
  priceTs: number;
}
