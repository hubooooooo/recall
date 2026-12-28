import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router";
import { Bar, BarChart, CartesianGrid, Cell, Legend, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { Page, PageHeader } from "@/components/PageHeader";
import { Skeleton } from "@/components/ui/skeleton";
import { api, type Insights } from "@/lib/api";
import { RELATIONS, platformColor, platformName } from "@/lib/utils";

const PLATFORM_ORDER = ["bilibili", "youtube", "douyin", "x", "xiaoyuzhou", "web"];
const RELATION_COLORS: Record<string, string> = { supports: "#4B57D6", extends: "#8E93D9", same_concept: "#B9BCE8", contradicts: "#C0392B", updates: "#D08A1E" };
const AXIS = { fontSize: 12, fill: "#75726B" };
// Legend text in grey: Recharts colours it like the series, and the light series would be unreadable.
const legend = (name: (v: string) => string = (v) => v) => ({
  iconType: "circle" as const, iconSize: 8, wrapperStyle: { fontSize: 12 },
  formatter: (v: unknown) => <span className="text-muted">{name(String(v))}</span>,
});

export function InsightsPage() {
  const { data, isLoading } = useQuery({ queryKey: ["insights"], queryFn: () => api<Insights>("/insights"), staleTime: 120_000 });
  if (isLoading || !data) {
    return <Page wide><PageHeader title="洞察" /><div className="mt-6 grid gap-4 sm:grid-cols-2">{[0, 1, 2, 3].map((i) => <Skeleton key={i} className="h-64" />)}</div></Page>;
  }
  const platforms = PLATFORM_ORDER.filter((p) => data.monthly.some((m) => Number(m[p] || 0) > 0));
  const monthly = data.monthly.map((m) => ({ ...m, label: `${Number(String(m.month).slice(5))} 月` }));
  const deep = Object.values(data.platforms).reduce((n, p) => n + p.deep, 0);
  const waiting = Object.values(data.platforms).reduce((n, p) => n + p.coarse + p.reading, 0);
  const toTranscribe = Object.values(data.platforms).reduce((n, p) => n + (p.to_transcribe || 0), 0);
  const progress = Object.entries(data.platforms)
    .map(([p, v]) => ({ name: platformName(p), 已精读: v.deep, 未精读: v.coarse + v.reading, 待转写: v.to_transcribe || 0, 失败: v.failed }))
    .sort((a, b) => (b.已精读 + b.未精读 + b.待转写) - (a.已精读 + a.未精读 + a.待转写));
  const relations = Object.entries(data.relations).map(([k, n]) => ({ key: k, name: RELATIONS[k]?.name || k, n })).sort((a, b) => b.n - a.n);
  const links = relations.reduce((n, r) => n + r.n, 0);
  const topics = data.categories.reduce((n, c) => n + c.topics, 0);
  const usage = data.usage.map((u) => ({ ...u, label: `${Number(u.day.slice(5, 7))}/${Number(u.day.slice(8))}`, 新分享: u.realtime, 旧收藏: u.backlog }));

  return (
    <Page wide>
      <PageHeader title="洞察" subtitle="你的收藏是怎么长起来的" />
      <div className="mt-6 grid grid-cols-2 gap-3 sm:grid-cols-4">
        <Kpi label="收藏" value={data.total} />
        <Kpi label="已精读" value={deep} hint={`未精读 ${waiting.toLocaleString()}${toTranscribe ? ` · 待转写 ${toTranscribe.toLocaleString()}` : ""}`} />
        <Kpi label="主题" value={topics} hint={`${data.categories.length} 个大类`} />
        <Kpi label="收藏之间的关联" value={links} />
      </div>

      <div className="mt-4 grid gap-4 lg:grid-cols-2">
        <Card title="每月新增收藏" note="抖音等导入的旧收藏没有原始收藏时间，算在导入的那个月">
          <ResponsiveContainer width="100%" height={240}>
            <BarChart data={monthly} margin={{ top: 8, right: 8, bottom: 0, left: -12 }}>
              <CartesianGrid vertical={false} stroke="#EEECE6" />
              <XAxis dataKey="label" tick={AXIS} tickLine={false} axisLine={false} />
              <YAxis tick={AXIS} tickLine={false} axisLine={false} />
              <Tooltip cursor={{ fill: "rgba(0,0,0,.03)" }} />
              <Legend {...legend(platformName)} />
              {platforms.map((p, i) => (
                <Bar key={p} dataKey={p} name={p} stackId="a" fill={platformColor(p) === "#1D1C1A" ? (i % 2 ? "#5B5953" : "#2B2A27") : platformColor(p)}
                  radius={i === platforms.length - 1 ? [3, 3, 0, 0] : 0} maxBarSize={36} />
              ))}
            </BarChart>
          </ResponsiveContainer>
        </Card>

        <Card title="各平台精读进度" note={`精读：AI 读完全文、写摘要、找关联；未精读的已能搜到，每天精读一批；待转写的没有字幕，批量精读时先跳过`}>
          <ResponsiveContainer width="100%" height={240}>
            <BarChart data={progress} layout="vertical" margin={{ top: 8, right: 16, bottom: 0, left: 8 }}>
              <CartesianGrid horizontal={false} stroke="#EEECE6" />
              <XAxis type="number" tick={AXIS} tickLine={false} axisLine={false} />
              <YAxis type="category" dataKey="name" tick={AXIS} tickLine={false} axisLine={false} width={64} />
              <Tooltip cursor={{ fill: "rgba(0,0,0,.03)" }} />
              <Legend {...legend()} />
              <Bar dataKey="已精读" stackId="p" fill="#4B57D6" maxBarSize={22} />
              <Bar dataKey="未精读" stackId="p" fill="#D9DCF5" maxBarSize={22} />
              <Bar dataKey="待转写" stackId="p" fill="#E6D3A8" maxBarSize={22} />
              <Bar dataKey="失败" stackId="p" fill="#C0392B" radius={[0, 3, 3, 0]} maxBarSize={22} />
            </BarChart>
          </ResponsiveContainer>
        </Card>

        <Card title="四个大类" note="精读过的收藏会被归到一个大类，下面再分主题">
          <ResponsiveContainer width="100%" height={220}>
            <BarChart data={data.categories} margin={{ top: 8, right: 8, bottom: 0, left: -12 }}>
              <CartesianGrid vertical={false} stroke="#EEECE6" />
              <XAxis dataKey="name" tick={AXIS} tickLine={false} axisLine={false} />
              <YAxis tick={AXIS} tickLine={false} axisLine={false} />
              <Tooltip cursor={{ fill: "rgba(0,0,0,.03)" }} />
              <Legend {...legend()} />
              <Bar dataKey="items" name="收藏" fill="#4B57D6" radius={[3, 3, 0, 0]} maxBarSize={32} />
              <Bar dataKey="topics" name="主题" fill="#B9BCE8" radius={[3, 3, 0, 0]} maxBarSize={32} />
            </BarChart>
          </ResponsiveContainer>
        </Card>

        <Card title="收藏之间的关联" note="AI 比较新收藏和旧收藏，判断它们是什么关系">
          <ResponsiveContainer width="100%" height={220}>
            <BarChart data={relations} layout="vertical" margin={{ top: 8, right: 24, bottom: 0, left: 8 }}>
              <XAxis type="number" hide />
              <YAxis type="category" dataKey="name" tick={AXIS} tickLine={false} axisLine={false} width={72} />
              <Tooltip cursor={{ fill: "rgba(0,0,0,.03)" }} />
              <Bar dataKey="n" name="条数" radius={[0, 3, 3, 0]} maxBarSize={20} label={{ position: "right", fontSize: 12, fill: "#75726B" }}>
                {relations.map((r) => <Cell key={r.key} fill={RELATION_COLORS[r.key] || "#B9BCE8"} />)}
              </Bar>
            </BarChart>
          </ResponsiveContainer>
        </Card>

        <Card title="最近涨得最快的主题" note="近 30 天新增的收藏数">
          <ol className="divide-y divide-line">
            {data.growing.map((t, i) => (
              <li key={t.id}>
                <Link to={`/app/topics/${t.id}`} className="flex items-center gap-3 py-2 hover:bg-black/[0.02]">
                  <span className="w-5 text-right font-mono text-xs text-faint">{i + 1}</span>
                  <span className="min-w-0 flex-1 truncate text-[14px] text-ink">{t.name}</span>
                  <span className="text-xs text-muted">{t.category}</span>
                  <span className="w-14 text-right text-[13px] font-medium text-accent-ink">+{t.new_30d}</span>
                </Link>
              </li>
            ))}
          </ol>
        </Card>

        <Card title="近 14 天的模型调用" note={`每天上限：新分享 ${data.quota.realtime} 次，旧收藏 ${data.quota.backlog} 次`}>
          <ResponsiveContainer width="100%" height={220}>
            <BarChart data={usage} margin={{ top: 8, right: 8, bottom: 0, left: -12 }}>
              <CartesianGrid vertical={false} stroke="#EEECE6" />
              <XAxis dataKey="label" tick={AXIS} tickLine={false} axisLine={false} interval={1} />
              <YAxis tick={AXIS} tickLine={false} axisLine={false} />
              <Tooltip cursor={{ fill: "rgba(0,0,0,.03)" }} />
              <Legend {...legend()} />
              <Bar dataKey="新分享" stackId="u" fill="#4B57D6" maxBarSize={20} />
              <Bar dataKey="旧收藏" stackId="u" fill="#B9BCE8" radius={[3, 3, 0, 0]} maxBarSize={20} />
            </BarChart>
          </ResponsiveContainer>
        </Card>
      </div>
    </Page>
  );
}

function Kpi({ label, value, hint }: { label: string; value: number; hint?: string }) {
  return (
    <div className="rounded-[var(--radius-card)] border border-line bg-panel px-4 py-3">
      <div className="text-[12.5px] text-muted">{label}</div>
      <div className="mt-1 text-[26px] font-semibold tracking-tight text-ink tabular-nums">{value.toLocaleString()}</div>
      {hint && <div className="text-[12px] text-faint">{hint}</div>}
    </div>
  );
}

function Card({ title, note, children }: { title: string; note?: string; children: React.ReactNode }) {
  return (
    <section className="rounded-[var(--radius-card)] border border-line bg-panel p-4">
      <h2 className="text-[15px] font-semibold text-ink">{title}</h2>
      {note && <p className="mb-2 mt-0.5 text-[12px] text-faint">{note}</p>}
      {children}
    </section>
  );
}
