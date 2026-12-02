import { clsx, type ClassValue } from "clsx";
import { twMerge } from "tailwind-merge";

export function cn(...inputs: ClassValue[]) {
  return twMerge(clsx(inputs));
}

export const PLATFORMS: Record<string, { name: string; color: string }> = {
  bilibili: { name: "B 站", color: "#FB7299" },
  youtube: { name: "YouTube", color: "#FF2D2D" },
  douyin: { name: "抖音", color: "#1D1C1A" },
  x: { name: "X", color: "#1D1C1A" },
  xiaoyuzhou: { name: "小宇宙", color: "#F5A623" },
  web: { name: "网页", color: "#8A877F" },
};
export const platformName = (p?: string | null) => (p && PLATFORMS[p]?.name) || p || "";
export const platformColor = (p?: string | null) => (p && PLATFORMS[p]?.color) || "#8A877F";

export const RELATIONS: Record<string, { name: string; tone: "accent" | "bad" | "warn" | "muted" }> = {
  supports: { name: "相互印证", tone: "accent" },
  same_concept: { name: "同一概念", tone: "muted" },
  extends: { name: "补充延伸", tone: "muted" },
  contradicts: { name: "观点相反", tone: "bad" },
  updates: { name: "有新进展", tone: "warn" },
};

export function when(iso?: string | null): string {
  if (!iso) return "";
  const d = new Date(iso);
  const day = (x: Date) => new Date(x.getFullYear(), x.getMonth(), x.getDate()).getTime();
  const days = Math.round((day(new Date()) - day(d)) / 86400000);  // calendar days, local time
  if (days < 1) return "今天";
  if (days < 2) return "昨天";
  if (days < 30) return `${days} 天前`;
  if (d.getFullYear() === new Date().getFullYear()) return `${d.getMonth() + 1} 月 ${d.getDate()} 日`;
  return `${d.getFullYear()} 年 ${d.getMonth() + 1} 月`;
}

/** When a saved item appeared: its publication date, else when it was saved (as the trails order them). */
export const appearedAt = (item: { when?: string | null; published_at?: string | null; collected_at?: string | null }) =>
  item.when || item.published_at || item.collected_at || null;

/** A calendar date in full, for trails: 2026 年 6 月 16 日. */
export function fullDate(iso?: string | null): string {
  if (!iso) return "";
  const d = new Date(iso);
  return `${d.getFullYear()} 年 ${d.getMonth() + 1} 月 ${d.getDate()} 日`;
}

/** 2026.06 — a date at the scale a trail is read at. */
export function yearMonth(iso?: string | null): string {
  if (!iso) return "";
  const d = new Date(iso);
  return `${d.getFullYear()}.${String(d.getMonth() + 1).padStart(2, "0")}`;
}

export function clock(seconds?: number | null): string {
  if (seconds === null || seconds === undefined) return "";
  const s = Math.floor(seconds);
  const mm = String(Math.floor((s % 3600) / 60)).padStart(2, "0");
  const ss = String(s % 60).padStart(2, "0");
  return s >= 3600 ? `${Math.floor(s / 3600)}:${mm}:${ss}` : `${Math.floor(s / 60)}:${ss}`;
}

export function duration(seconds?: number | null): string {
  if (!seconds) return "";
  const m = Math.round(seconds / 60);
  return m >= 60 ? `${Math.floor(m / 60)} 小时 ${m % 60} 分` : `${Math.max(1, m)} 分钟`;
}

export function clip(text: string | null | undefined, n: number): string {
  const chars = [...(text || "")];
  return chars.length > n ? chars.slice(0, n).join("") + "…" : chars.join("");
}
