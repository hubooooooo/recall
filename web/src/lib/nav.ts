import { Activity, BookOpen, ChartColumn, ListTodo, MessageSquare, Network, Newspaper, PenLine, Settings, Waypoints } from "lucide-react";

const TRAILS = { to: "/app/trails", label: "脉络", icon: Waypoints };
export const NAV = [
  { to: "/app/chat", label: "对话", icon: MessageSquare },
  { to: "/app/library", label: "知识库", icon: BookOpen },
  TRAILS,
  { to: "/app/graph", label: "知识图谱", icon: Network },
];
/** Phones: the bottom bar has room for three pages beside search and 更多. */
export const TABS = NAV.filter((n) => n !== TRAILS);
export const WORK = [
  { to: "/app/insights", label: "洞察", icon: ChartColumn },
  { to: "/app/digests", label: "日报和周报", icon: Newspaper },
  { to: "/app/actions", label: "行动", icon: ListTodo },
  { to: "/app/outputs", label: "输出", icon: PenLine },
];
export const SYSTEM = [
  { to: "/app/sources", label: "采集状态", icon: Activity },
  { to: "/app/settings", label: "设置", icon: Settings },
];
/** Phones show these under the 更多 tab. */
export const MORE_PAGES = [TRAILS, ...WORK, ...SYSTEM];
