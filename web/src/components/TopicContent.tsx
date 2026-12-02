import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useNavigate } from "react-router";
import { toast } from "sonner";
import { MessageSquareText, PenLine, RefreshCw, Waypoints } from "lucide-react";
import { ItemRow } from "@/components/ItemRow";
import { PointList } from "@/components/CitedMarkdown";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { api, type TopicDetail } from "@/lib/api";
import { newChatId } from "@/lib/chats";
import { useItemParam } from "@/lib/useItemParam";
import { when } from "@/lib/utils";

const SECTIONS: { key: "consensus" | "disputes" | "timeline" | "my_views" | "outdated"; title: string }[] = [
  { key: "consensus", title: "核心观点" }, { key: "disputes", title: "分歧与争议" }, { key: "timeline", title: "时间线" },
  { key: "my_views", title: "我的观点" }, { key: "outdated", title: "可能已过时的内容" },
];

/** A topic's page (written by the model from its items) and its items. Used by the graph's side panel and /app/topics/:id. */
export function TopicContent({ id, compact }: { id: number; compact?: boolean }) {
  const navigate = useNavigate();
  const client = useQueryClient();
  const [selected, openItem] = useItemParam();
  const { data, isLoading, error } = useQuery({
    queryKey: ["topic", id],
    queryFn: () => api<TopicDetail>(`/topics/${id}`),
    refetchInterval: (q) => (q.state.data?.generating ? 8000 : false),  // a page is being written or rewritten
  });
  const refresh = useMutation({
    mutationFn: () => api(`/topics/${id}/refresh`, { method: "POST" }),
    onSuccess: () => { toast("已开始重写主题页，大约一分钟"); client.invalidateQueries({ queryKey: ["topic", id] }); },
  });
  if (isLoading) return <div className="space-y-3"><Skeleton className="h-7 w-1/2" /><Skeleton className="h-4 w-full" /><Skeleton className="h-24 w-full" /></div>;
  if (error || !data) return <p className="text-muted">{(error as Error)?.message || "没有这个主题"}</p>;

  const { topic, page, items } = data;
  const numberOf = new Map(items.map((item, n) => [item.id, n + 1]));
  const done = items.filter((i) => i.stage === "done").length;
  const ask = `「${topic.name}」这个主题，我收藏的内容都怎么说？`;
  return (
    <div className="space-y-5">
      <div>
        <div className="flex flex-wrap items-center gap-2 text-[13px] text-muted">
          {data.category && <Badge>{data.category.name}</Badge>}
          <span>{topic.item_count} 条收藏</span>
          {topic.page_updated_at && <span>主题页更新于{when(topic.page_updated_at)}</span>}
          {data.generating && page && <Badge tone="accent">正在更新</Badge>}
        </div>
        <h2 className={compact ? "mt-2 text-[20px] font-semibold" : "mt-2 text-[26px] font-semibold tracking-tight"}>{topic.name}</h2>
        {topic.description && <p className="mt-1 text-[14px] leading-relaxed text-muted">{topic.description}</p>}
        <div className="mt-3 flex flex-wrap gap-2">
          <Button size="sm" variant="soft" onClick={() => navigate(`/app/chat/${newChatId()}?q=${encodeURIComponent(ask)}`)}><MessageSquareText /> 问这个主题</Button>
          {items.length > 1 && <Button size="sm" variant="outline" onClick={() => navigate(`/app/trails/${id}`)}><Waypoints /> 看脉络</Button>}
          {done > 0 && <Button size="sm" variant="outline" onClick={() => navigate(`/app/outputs?kind=write&topic=${id}`)}><PenLine /> 用它写东西</Button>}
          {compact && <Link to={`/app/topics/${id}`} className="inline-flex h-8 items-center px-2 text-[13px] text-accent-ink hover:underline">打开主题页 →</Link>}
          {!compact && page && done >= 2 && (
            <Button size="sm" variant="ghost" disabled={refresh.isPending || data.generating} onClick={() => refresh.mutate()}><RefreshCw /> 重写主题页</Button>
          )}
        </div>
      </div>

      {page ? (
        <>
          {page.one_liner && <p className="rounded-xl bg-accent-soft/70 px-4 py-3 text-[15px] leading-relaxed text-ink">{page.one_liner}</p>}
          {SECTIONS.map(({ key, title }) => page[key]?.length ? (
            <section key={key}>
              <h3 className="mb-2 text-[13px] font-medium text-faint">{title}</h3>
              <PointList points={page[key]!} numberOf={numberOf} />
            </section>
          ) : null)}
        </>
      ) : (
        <p className="rounded-xl bg-sidebar px-4 py-3 text-[14px] text-muted">
          {done < 2 ? "这个主题目前只有一条精读过的内容，收藏到第二条时会写主题页。" : "主题页正在生成，大约一分钟，完成后会自动出现。"}
        </p>
      )}

      <section>
        <h3 className="mb-1 text-[13px] font-medium text-faint">这个主题下的收藏 · {items.length}</h3>
        <div className="-mx-3">
          {items.map((item) => (
            <div key={item.id} className="flex items-start">
              <span className="w-6 shrink-0 pt-4 text-right font-mono text-[11px] text-faint">{numberOf.get(item.id)}</span>
              <div className="min-w-0 flex-1"><ItemRow item={item} onOpen={openItem} active={selected === item.id} /></div>
            </div>
          ))}
        </div>
      </section>

      {!compact && data.related.length > 0 && (  // the graph's panel lists connections itself
        <section>
          <h3 className="mb-2 text-[13px] font-medium text-faint">相关主题</h3>
          <div className="flex flex-wrap gap-1.5">
            {data.related.map((t) => (
              <Link key={t.id} to={`/app/topics/${t.id}`}><Badge tone="accent" className="hover:bg-[#E2E5FB]">{t.name} · {t.shared}</Badge></Link>
            ))}
          </div>
        </section>
      )}
    </div>
  );
}
