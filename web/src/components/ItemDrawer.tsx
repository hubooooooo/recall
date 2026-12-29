import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { ExternalLink, MessageSquareText, Plus, RotateCw, Sparkles, Trash2, Waypoints } from "lucide-react";
import { useNavigate } from "react-router";
import { toast } from "sonner";
import { Badge, PlatformMark } from "@/components/ui/badge";
import { Button, buttonVariants } from "@/components/ui/button";
import { Sheet } from "@/components/ui/sheet";
import { Skeleton } from "@/components/ui/skeleton";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { Confirm } from "@/components/Confirm";
import { Cover } from "@/components/Cover";
import { api, type Item, type ItemDetail, type ItemLink, type SimilarItem } from "@/lib/api";
import { inProgress, refreshItemViews } from "@/lib/refresh";
import { useItemParam } from "@/lib/useItemParam";
import { RELATIONS, appearedAt, clock, cn, duration, when, yearMonth } from "@/lib/utils";

function deepLink(url: string, platform: string, t: number): string {
  const s = Math.floor(t);
  if (platform === "youtube") return `${url}${url.includes("?") ? "&" : "?"}t=${s}s`;
  if (platform === "bilibili") return `${url}${url.includes("?") ? "&" : "?"}t=${s}`;
  return url;
}

const ACTION_STATUS = {
  open: { name: "已在待办", tone: "accent" }, done: { name: "已完成", tone: "good" }, dropped: { name: "不做了", tone: "muted" },
} as const;

/** Details of one saved item, opened from anywhere with ?item=<id>. */
export function ItemDrawer() {
  const [itemId, setItemId] = useItemParam();
  const open = itemId !== null;
  return (
    <Sheet open={open} onOpenChange={(o) => !o && setItemId(null)} title="收藏详情">
      {open && <ItemDetailView key={itemId} id={itemId} onOpenItem={setItemId} onClose={() => setItemId(null)} />}
    </Sheet>
  );
}

function ItemDetailView({ id, onOpenItem, onClose }: { id: number; onOpenItem: (id: number) => void; onClose: () => void }) {
  const navigate = useNavigate();
  const client = useQueryClient();
  // While the item is still being processed, check back every few seconds; refresh the lists once it settles.
  const { data, isLoading, error } = useQuery({
    queryKey: ["item", id], queryFn: () => api<ItemDetail>(`/items/${id}`),
    refetchInterval: (query) => (inProgress(query.state.data?.item.stage) ? 5000 : false),
  });
  const stage = data?.item.stage;
  const wasInProgress = useRef(false);
  useEffect(() => {
    if (wasInProgress.current && stage && !inProgress(stage)) refreshItemViews(client);
    wasInProgress.current = inProgress(stage);
  }, [stage, client]);
  const deepen = useMutation({
    mutationFn: () => api(`/items/${id}/deepen`, { method: "POST" }),
    onSuccess: () => { toast("已排上精读，几分钟后回来看"); refreshItemViews(client, id); },
  });
  const retry = useMutation({
    mutationFn: () => api(`/items/${id}/retry`, { method: "POST" }),
    onSuccess: () => { toast("已重新开始处理"); refreshItemViews(client, id); },
  });
  const [confirmDelete, setConfirmDelete] = useState(false);
  const remove = useMutation({
    mutationFn: () => api(`/items/${id}?confirm=true`, { method: "DELETE" }),
    onSuccess: () => { toast("已删除"); client.removeQueries({ queryKey: ["item", id] }); refreshItemViews(client); onClose(); },
    onError: (e) => toast((e as Error).message),
  });
  const stillValid = useMutation({
    mutationFn: () => api(`/items/${id}/still-valid`, { method: "POST" }),
    onSuccess: () => { toast("已取消过时标记"); refreshItemViews(client, id); },
  });
  const addAction = useMutation({
    mutationFn: (text: string) => api(`/items/${id}/actions`, { method: "POST", body: { text } }),
    onSuccess: () => toast("已加入待办，在「行动」里看"),
    onSettled: () => { client.invalidateQueries({ queryKey: ["actions"] }); return client.invalidateQueries({ queryKey: ["item", id] }); },
  });

  if (isLoading) {
    return <div className="space-y-4 p-6 pt-14"><Skeleton className="aspect-video w-full" /><Skeleton className="h-6 w-3/4" /><Skeleton className="h-20 w-full" /></div>;
  }
  if (error || !data) return <div className="p-6 pt-14 text-muted">{(error as Error)?.message || "没有这条内容"}</div>;

  const { item, insight } = data;
  const portrait = item.platform === "douyin";
  // A deep-read item has judged links and topics of its own; one that was not has what it is close to.
  const similar = data.links.length ? [] : data.similar || [];
  const trailTopics = data.links.length ? data.topics : data.trails || [];
  return (
    <div className="scroll-quiet flex-1 overflow-y-auto">
      <div className={cn("bg-sidebar", portrait ? "flex justify-center py-5" : "")}>
        <Cover item={item} className={cn(portrait ? "h-64 w-48" : "aspect-video w-full rounded-none")} />
      </div>
      <div className="space-y-4 p-6">
        <div>
          <h2 className="text-[19px] font-semibold leading-snug text-ink">{item.title || item.canonical_url}</h2>
          <div className="mt-2 flex flex-wrap items-center gap-x-3 gap-y-1 text-[13px] text-muted">
            <PlatformMark platform={item.platform} className="text-[13px]" />
            {item.author && <span>{item.author}</span>}
            {item.collected_at && <span>{when(item.collected_at)}收藏</span>}
            {item.duration_s ? <span>{duration(item.duration_s)}</span> : null}
          </div>
        </div>
        <div className="flex flex-wrap gap-2">
          {item.canonical_url && (
            <a className={buttonVariants({ variant: "default", size: "sm" })} href={item.canonical_url} target="_blank" rel="noopener noreferrer">
              <ExternalLink /> 打开原视频
            </a>
          )}
          <Button variant="soft" size="sm" onClick={() => navigate(`/app/chat?about=${item.id}`)}>
            <MessageSquareText /> 就这条提问
          </Button>
          {item.depth === "coarse" && item.stage === "coarse" && (
            <Button variant="outline" size="sm" disabled={deepen.isPending} onClick={() => deepen.mutate()}><Sparkles /> 现在精读</Button>
          )}
          {item.stage === "failed" && (
            <Button variant="outline" size="sm" disabled={retry.isPending} onClick={() => retry.mutate()}><RotateCw /> 重试</Button>
          )}
          <Button variant="ghost" size="sm" className="ml-auto text-muted hover:text-bad" onClick={() => setConfirmDelete(true)}><Trash2 /> 删除</Button>
        </div>
        <Confirm open={confirmDelete} onOpenChange={setConfirmDelete} title="从第二大脑删除这条收藏？"
          body="摘要、文字稿和关联都会一起删除，不能恢复。平台上的原收藏不受影响。" confirmText="删除" danger onConfirm={() => remove.mutate()} />
        {item.stage === "failed" && item.error && <p className="rounded-lg bg-[#FBE9E7] px-3 py-2 text-[13px] text-bad">{item.error}</p>}
        {item.outdated_status && (
          <div className="rounded-lg bg-[#FBF0E1] px-3 py-2 text-[13px] leading-relaxed text-warn">
            <strong className="font-medium">这条可能已过时：</strong>{item.outdated_reason || "有更新的内容"}
            {data.superseded_by && (
              <> 更新的内容见 <button type="button" className="underline underline-offset-2" onClick={() => onOpenItem(data.superseded_by!.id)}>《{data.superseded_by.title}》</button>。</>
            )}
            <div className="mt-1.5"><Button size="sm" variant="outline" className="h-7 bg-panel" disabled={stillValid.isPending} onClick={() => stillValid.mutate()}>仍然有效</Button></div>
          </div>
        )}

        <Tabs defaultValue="summary">
          <TabsList>
            <TabsTrigger value="summary">摘要</TabsTrigger>
            <TabsTrigger value="transcript" disabled={!data.transcript.length && !data.body_text}>文字稿</TabsTrigger>
            <TabsTrigger value="links">前文和后续{data.links.length ? ` ${data.links.length}` : similar.length ? ` ≈${similar.length}` : ""}</TabsTrigger>
          </TabsList>

          <TabsContent value="summary" className="space-y-5 pt-4">
            {insight ? (
              <>
                {insight.recall_note_zh && (
                  <div className="rounded-lg bg-accent-soft px-3 py-2.5 text-[13.5px] leading-relaxed text-accent-ink">
                    <div className="mb-0.5 text-[12px] font-medium">你已经知道的</div>{insight.recall_note_zh}
                  </div>
                )}
                <p className="text-[15px] leading-[1.85] text-ink">{insight.summary_zh}</p>
                {insight.points?.length > 0 && <Section title="要点"><ul className="md">{insight.points.map((p, i) => <li key={i}>{p}</li>)}</ul></Section>}
                {insight.quotes?.length > 0 && <Section title="原话">{insight.quotes.map((q, i) => <blockquote key={i} className="mb-2 border-l-[3px] border-line-strong pl-3 text-[14px] leading-relaxed text-ink-2">{q}</blockquote>)}</Section>}
                {data.actions && data.actions.length > 0 && (
                  <Section title="可以做的事">
                    <ul className="divide-y divide-line">
                      {data.actions.map((a, i) => (
                        <li key={i} className="flex items-start gap-3 py-2 text-[14.5px] leading-relaxed text-ink-2">
                          <span className="min-w-0 flex-1">{a.text}</span>
                          {a.status && <Badge tone={ACTION_STATUS[a.status].tone} className="mt-1 shrink-0">{ACTION_STATUS[a.status].name}</Badge>}
                          {(a.status === "" || a.status === "dropped") && (
                            <Button size="sm" variant="outline" className="h-7 shrink-0" disabled={addAction.isPending} onClick={() => addAction.mutate(a.text)}>
                              <Plus /> {a.status ? "重新加入" : "加入待办"}
                            </Button>
                          )}
                        </li>
                      ))}
                    </ul>
                  </Section>
                )}
              </>
            ) : (
              <p className="text-[14px] text-muted">{item.depth !== "coarse" ? "还在处理，稍后会有摘要。"
                : item.stage === "coarse" && item.needs_transcript ? "这条没有字幕，要先把声音转成文字才能精读，每天的批量精读先跳过了它，目前只有标题和简介。点「现在精读」，会先转写再给出摘要和要点，内容越长花的时间和费用越多。"
                : "这条还没精读，目前只有标题和简介。点「现在精读」，几分钟后会有摘要和要点。"}</p>
            )}
            {(data.topics.length > 0 || data.concepts.length > 0) && (
              <Section title="主题和概念">
                <div className="flex flex-wrap gap-1.5">
                  {data.topics.map((t) => (
                    <button key={t.id} type="button" onClick={() => navigate(`/app/library?topic=${t.id}&topicName=${encodeURIComponent(t.name)}`)}>
                      <Badge tone="accent" className="hover:bg-[#E2E5FB]">{t.name}</Badge>
                    </button>
                  ))}
                  {data.concepts.map((c) => <Badge key={c.id}>{c.name}</Badge>)}
                </div>
              </Section>
            )}
          </TabsContent>

          <TabsContent value="transcript" className="pt-4">
            {data.transcript.length ? (
              <ol className="space-y-1">
                {data.transcript.map((seg, i) => (
                  <li key={i} className="flex gap-3 text-[14px] leading-relaxed">
                    <a href={deepLink(item.canonical_url, item.platform, seg.start)} target="_blank" rel="noopener noreferrer"
                      className="w-12 shrink-0 pt-0.5 font-mono text-xs text-faint hover:text-accent-ink">{clock(seg.start)}</a>
                    <span className="text-ink-2">{seg.text}</span>
                  </li>
                ))}
              </ol>
            ) : <p className="whitespace-pre-wrap text-[14px] leading-relaxed text-ink-2">{data.body_text}</p>}
          </TabsContent>

          <TabsContent value="links" className="space-y-5 pt-4">
            {trailTopics.length > 0 && (
              <div className="flex flex-wrap items-center gap-1.5 text-[13px] text-muted">
                <Waypoints className="size-3.5" /> 在脉络里看
                {trailTopics.map((t) => (
                  <button key={t.id} type="button" onClick={() => navigate(`/app/trails/${t.id}?focus=${item.id}`)}>
                    <Badge tone="accent" className="hover:bg-[#E2E5FB]">{t.name}</Badge>
                  </button>
                ))}
              </div>
            )}
            {data.links.length ? (
              <>
                <LinkGroup title="前文 · 比它早的" rows={data.links.filter((l) => l.earlier !== false).map(linkRow)} onOpenItem={onOpenItem} />
                <LinkGroup title="后续 · 比它晚的" rows={data.links.filter((l) => l.earlier === false).map(linkRow)} onOpenItem={onOpenItem} />
              </>
            ) : similar.length ? (
              <>
                <p className="rounded-lg bg-sidebar px-3 py-2 text-[13px] leading-relaxed text-muted">
                  这条还没精读。下面是按相似度找到的精读内容，具体是什么关系没有判断过；精读之后会给出前文和后续。
                </p>
                <LinkGroup title="相近 · 比它早的" rows={similar.filter((s) => s.earlier).map(similarRow)} onOpenItem={onOpenItem} />
                <LinkGroup title="相近 · 比它晚的" rows={similar.filter((s) => !s.earlier).map(similarRow)} onOpenItem={onOpenItem} />
              </>
            ) : <p className="text-[14px] text-muted">还没有找到和它相关的收藏。</p>}
          </TabsContent>
        </Tabs>
      </div>
    </div>
  );
}

type LinkRow = { key: number; other: Item; label: string; tone: "accent" | "bad" | "warn" | "muted" | "outline"; note: string };

/** A judged link: its relation and the reason. */
const linkRow = (l: ItemLink): LinkRow => {
  const rel = RELATIONS[l.relation] || { name: l.relation, tone: "muted" as const };
  return { key: l.id, other: l.other, label: rel.name, tone: rel.tone, note: l.rationale_zh };
};
/** A deep-read item this one is merely close to (it was not deep-read itself): no relation, no reason. */
const similarRow = (s: SimilarItem): LinkRow => ({ key: s.other.id, other: s.other, label: "相近", tone: "outline", note: s.other.summary_zh || "" });

/** The related items on one side of this one in time, strongest first. */
function LinkGroup({ title, rows, onOpenItem }: { title: string; rows: LinkRow[]; onOpenItem: (id: number) => void }) {
  if (!rows.length) return null;
  return (
    <section>
      <h3 className="text-xs font-medium tracking-wide text-faint">{title} {rows.length} 条</h3>
      <ul className="mt-1 divide-y divide-line">
        {rows.map((row) => (
          <li key={row.key}>
            <button type="button" onClick={() => onOpenItem(row.other.id)} className="flex w-full gap-3 py-3 text-left hover:bg-black/[0.02]">
              <Cover item={row.other} className="h-12 w-20 shrink-0" />
              <div className="min-w-0 flex-1">
                <div className="flex items-center gap-2"><Badge tone={row.tone} className="shrink-0">{row.label}</Badge>
                  <span className="min-w-0 flex-1 truncate text-[14px] font-medium text-ink">{row.other.title}</span>
                  <span className="shrink-0 text-[12px] tabular-nums text-faint">{yearMonth(appearedAt(row.other))}</span></div>
                {row.note && <p className="mt-1 line-clamp-2 text-[13px] leading-relaxed text-muted">{row.note}</p>}
              </div>
            </button>
          </li>
        ))}
      </ul>
    </section>
  );
}

function Section({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <section>
      <h3 className="mb-2 text-xs font-medium tracking-wide text-faint">{title}</h3>
      {children}
    </section>
  );
}
