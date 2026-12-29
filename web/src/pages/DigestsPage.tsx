import { useEffect, useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { Link, useParams } from "react-router";
import { toast } from "sonner";
import { ArrowRight, CalendarDays, Sparkles } from "lucide-react";
import { PointList } from "@/components/CitedMarkdown";
import { Page, PageHeader } from "@/components/PageHeader";
import { ProposalList } from "@/components/Proposals";
import { Badge, PlatformMark } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { api, type Digest, type DigestSummary, type ItemBrief } from "@/lib/api";
import { useItemParam } from "@/lib/useItemParam";
import { RELATIONS, when } from "@/lib/utils";

const WAIT_MS = 300_000;

export function DigestsPage() {
  // After 生成: check every 10 s (for up to 5 minutes) until a digest newer than the click shows up.
  const [waitingSince, setWaitingSince] = useState<number | null>(null);
  const { data, isLoading } = useQuery({
    queryKey: ["digests"], queryFn: () => api<DigestSummary[]>("/digests?limit=60"),
    refetchInterval: () => (waitingSince && Date.now() - waitingSince < WAIT_MS ? 10_000 : false),
  });
  useEffect(() => {
    if (waitingSince && data?.some((d) => new Date(d.created_at).getTime() > waitingSince)) {
      setWaitingSince(null);
      toast("已生成");
    }
  }, [data, waitingSince]);
  // Still nothing after 5 minutes: stop waiting so the buttons work again, and say so.
  useEffect(() => {
    if (!waitingSince) return;
    const timer = setTimeout(() => {
      setWaitingSince(null);
      toast("还没生成好，稍后刷新看看");
    }, Math.max(0, waitingSince + WAIT_MS - Date.now()));
    return () => clearTimeout(timer);
  }, [waitingSince]);
  const make = useMutation({
    mutationFn: (kind: "daily" | "weekly") => api("/digests", { method: "POST", body: { kind } }),
    onSuccess: () => { toast("正在生成，大约一分钟，好了会出现在列表里"); setWaitingSince(Date.now()); },
    onError: (err) => toast((err as Error).message),
  });
  const busy = make.isPending || waitingSince !== null;
  return (
    <Page>
      <PageHeader title="日报和周报" subtitle={<>每天挑最值得看的新关联，每周总结收获和观点变化 · <Link to="/app/settings" className="text-accent-ink">整理时间</Link></>}
        actions={<>
          <Button size="sm" variant="outline" disabled={busy} onClick={() => make.mutate("daily")}><Sparkles /> 生成今天的日报</Button>
          <Button size="sm" variant="outline" disabled={busy} onClick={() => make.mutate("weekly")}><CalendarDays /> 生成本周总结</Button>
        </>} />
      <div className="mt-6 divide-y divide-line rounded-[var(--radius-card)] border border-line bg-panel">
        {isLoading && <div className="p-4"><Skeleton className="h-5 w-2/3" /></div>}
        {data && data.length === 0 && <p className="p-6 text-center text-[14px] text-muted">还没有日报。每天晚上会把当天最值得看的新关联推给你。</p>}
        {data?.map((d) => (
          <Link key={d.id} to={`/app/digests/${d.id}`} className="flex items-center gap-3 px-4 py-3.5 hover:bg-black/[0.02]">
            <Badge tone={d.kind === "weekly" ? "accent" : "muted"}>{d.kind === "weekly" ? "周报" : "日报"}</Badge>
            <span className="min-w-0 flex-1 truncate text-[14.5px] text-ink">{d.title}</span>
            <span className="shrink-0 text-[12.5px] text-faint">{when(d.created_at)}</span>
          </Link>
        ))}
      </div>
    </Page>
  );
}

function ItemLink({ item }: { item: ItemBrief }) {
  const [, openItem] = useItemParam();
  return (
    <button type="button" onClick={() => openItem(item.id)} className="text-left text-[14.5px] font-medium text-ink hover:text-accent-ink">
      《{item.title}》{item.outdated && <Badge tone="warn" className="ml-1">可能已过时</Badge>}
    </button>
  );
}

export function DigestPage() {
  const { digestId = "" } = useParams();
  const { data: d, isLoading, error } = useQuery({ queryKey: ["digest", digestId], queryFn: () => api<Digest>(`/digests/${digestId}`) });
  if (error) return <Page><p className="text-muted">{(error as Error).message || "没有这份日报"} · <Link to="/app/digests" className="text-accent-ink">回到列表</Link></p></Page>;
  if (isLoading || !d) return <Page><Skeleton className="h-8 w-2/3" /><Skeleton className="mt-4 h-40 w-full" /></Page>;
  const items = d.items || {};
  const numberOf = new Map(Object.keys(items).map((k, n) => [Number(k), n + 1]));
  const s = d.stats;
  return (
    <Page>
      <div className="flex flex-wrap items-center gap-2 text-[13px] text-muted">
        <Badge tone="accent">{d.kind === "weekly" ? "每周总结" : "新关联日报"}</Badge><span>{d.period_key}</span>
        <Link to="/app/digests" className="ml-auto text-accent-ink">往期 <ArrowRight className="inline size-3.5" /></Link>
      </div>
      <h1 className="mt-3 text-[24px] font-semibold leading-snug tracking-tight">{d.headline || d.title}</h1>

      {d.kind === "daily" ? (
        <div className="mt-6 space-y-3">
          {(d.picks || []).length === 0 && <p className="text-muted">今天还没有发现新关联。</p>}
          {(d.picks || []).map((p) => {
            const rel = RELATIONS[p.relation] || { name: p.relation, tone: "muted" as const };
            return (
              <div key={p.link_id} className="rounded-[var(--radius-card)] border border-line bg-panel p-4">
                <div className="flex flex-wrap items-center gap-2"><ItemLink item={p.src} /><Badge tone={rel.tone}>{rel.name}</Badge><ItemLink item={p.dst} /></div>
                {p.note && <p className="mt-2 text-[14.5px] leading-relaxed text-ink">{p.note}</p>}
                {p.rationale && p.rationale !== p.note && <p className="mt-1 text-[13px] leading-relaxed text-muted">{p.rationale}</p>}
              </div>
            );
          })}
          {d.candidates && d.picks && d.candidates > d.picks.length ? <p className="text-[13px] text-muted">今天一共发现 {d.candidates} 条关联，这里挑了最值得看的 {d.picks.length} 条。</p> : null}
        </div>
      ) : (
        <div className="mt-6 space-y-6">
          {s && (
            <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
              <Stat label="新收藏" value={s.saved} />
              <Stat label={`读完（旧收藏 ${s.deep_read_imports || 0}）`} value={s.read} />
              <Stat label="新关联" value={s.links} />
              <Stat label="待办完成" value={s.actions?.done || s.actions?.open ? `${s.actions.done || 0}/${(s.actions.done || 0) + (s.actions.open || 0)}` : "没有待办"} />
            </div>
          )}
          {s?.hot && s.hot.length > 0 && (
            <div className="flex flex-wrap gap-1.5">{s.hot.map((t) => <Link key={t.id} to={`/app/topics/${t.id}`}><Badge tone="accent">{t.name} +{t.new_7d}</Badge></Link>)}</div>
          )}
          {d.gains && d.gains.length > 0 && <Section title="本周收获"><PointList points={d.gains} numberOf={numberOf} /></Section>}
          {d.changes && d.changes.length > 0 && <Section title="观点变化"><PointList points={d.changes} numberOf={numberOf} /></Section>}
          {d.next_week && d.next_week.length > 0 && <Section title="下周可以"><ul className="md">{d.next_week.map((t, i) => <li key={i}>{t}</li>)}</ul></Section>}
          {Object.keys(items).length > 0 && (
            <Section title={`出处 · ${Object.keys(items).length} 条`}>
              <ol className="space-y-1.5">{Object.values(items).map((i, n) => (
                <li key={i.id} className="flex items-baseline gap-2"><span className="w-5 text-right font-mono text-xs text-faint">{n + 1}</span><ItemLink item={i} /><PlatformMark platform={i.platform} /></li>
              ))}</ol>
            </Section>
          )}
          {d.proposals && d.proposals.length > 0 && <Section title="主题整理建议"><ProposalList proposals={d.proposals} /></Section>}
        </div>
      )}
    </Page>
  );
}

function Stat({ label, value }: { label: string; value: number | string }) {
  return <div className="rounded-[var(--radius-card)] border border-line bg-panel px-4 py-3"><div className="text-[12px] text-muted">{label}</div><div className="mt-1 text-[24px] font-semibold tabular-nums">{value}</div></div>;
}
function Section({ title, children }: { title: string; children: React.ReactNode }) {
  return <section><h2 className="mb-2 text-[13px] font-medium text-faint">{title}</h2>{children}</section>;
}
