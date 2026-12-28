import { useEffect, useMemo, useRef, useState } from "react";
import { useOutletContext, useSearchParams } from "react-router";
import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { Plus, Search, X } from "lucide-react";
import { Button } from "@/components/ui/button";
import { ItemRow } from "@/components/ItemRow";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { api, query, type Item, type Status } from "@/lib/api";
import { inProgress } from "@/lib/refresh";
import { useItemParam } from "@/lib/useItemParam";
import { cn, platformColor } from "@/lib/utils";

const PLATFORM_FILTERS = [
  { value: "", label: "全部" }, { value: "bilibili", label: "B 站" }, { value: "youtube", label: "YouTube" },
  { value: "douyin", label: "抖音" }, { value: "x", label: "X" }, { value: "xiaoyuzhou", label: "小宇宙" },
];
const STATUS_FILTERS: { value: string; label: string; params: Record<string, string> }[] = [
  { value: "", label: "全部", params: {} },
  { value: "deep", label: "已精读", params: { depth: "deep" } },
  { value: "coarse", label: "未精读", params: { stage: "coarse" } },
  { value: "to_transcribe", label: "待转写", params: { stage: "to_transcribe" } },
  { value: "processing", label: "处理中", params: { stage: "processing" } },
  { value: "failed", label: "失败", params: { stage: "failed" } },
];
const PAGE = 30;

type ItemsPage = { items: Item[]; next_before_id: number | null };

export function LibraryPage() {
  const [params, setParams] = useSearchParams();
  const [itemId, openItem] = useItemParam();
  const platform = params.get("platform") || "";
  const status = params.get("status") || "";
  const topic = params.get("topic");
  const topicName = params.get("topicName");
  const q = params.get("q") || "";
  const [text, setText] = useState(q);
  const { addLink } = useOutletContext<{ addLink: () => void }>();

  const set = (key: string, value: string | null) => setParams((p) => {
    const n = new URLSearchParams(p);
    if (value) n.set(key, value); else n.delete(key);
    if (key === "topic" && !value) n.delete("topicName");
    return n;
  }, { replace: true });

  // The address changed from elsewhere (the sidebar link, a topic badge): show what the list is using.
  useEffect(() => { setText((t) => (t.trim() === q ? t : q)); }, [q]);

  useEffect(() => {  // search as you type, a moment after the last key
    const t = setTimeout(() => { if (text.trim() !== q) set("q", text.trim() || null); }, 350);
    return () => clearTimeout(t);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [text]);

  const { data: totals } = useQuery({ queryKey: ["status"], queryFn: () => api<Status>("/status"), staleTime: 60_000 });
  const filters = useMemo(() => ({ platform, topic_id: topic, ...(STATUS_FILTERS.find((s) => s.value === status)?.params || {}) }),
    [platform, status, topic]);

  const browse = useInfiniteQuery({
    queryKey: ["items", filters],
    queryFn: ({ pageParam }) => api<ItemsPage>(`/items${query({ ...filters, limit: PAGE, before_id: pageParam })}`),
    initialPageParam: undefined as number | undefined,
    getNextPageParam: (last) => last.next_before_id ?? undefined,
    enabled: !q,
    // New saves at the top are still being processed: check again until they settle.
    refetchInterval: (query) => (query.state.data?.pages[0]?.items.some((i) => inProgress(i.stage)) ? 10_000 : false),
  });
  const search = useQuery({
    queryKey: ["search", q, 40],
    queryFn: () => api<{ items: Item[] }>(`/search${query({ q, limit: 40 })}`),
    enabled: !!q,
    staleTime: 60_000,
  });

  const items: Item[] = q
    ? (search.data?.items || []).filter((i) => (!platform || i.platform === platform))
    : (browse.data?.pages.flatMap((p) => p.items) || []);
  const loading = q ? search.isLoading : browse.isLoading;

  // Load the next page when the end of the list comes into view.
  const sentinel = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const el = sentinel.current;
    if (!el || q) return;
    const io = new IntersectionObserver((entries) => {
      if (entries[0].isIntersecting && browse.hasNextPage && !browse.isFetchingNextPage) browse.fetchNextPage();
    }, { rootMargin: "400px" });
    io.observe(el);
    return () => io.disconnect();
  }, [q, browse]);

  // Counted by stage, so items still being processed (new saves and deep reads alike) are included.
  const IN_PROGRESS = ["queued", "fetching", "transcribing", "understanding", "embedding", "linking"];
  const processing = totals ? IN_PROGRESS.reduce((n, s) => n + (totals.stages[s] || 0), 0) : 0;
  const total = totals ? Object.values(totals.stages).reduce((n, c) => n + c, 0) : null;

  return (
    <div className="scroll-quiet h-full overflow-y-auto">
      <div className="mx-auto max-w-[920px] px-4 pb-16 pt-7 sm:px-8">
        <header className="flex flex-wrap items-end justify-between gap-3">
          <div>
            <h1 className="text-[24px] font-semibold tracking-tight text-ink">知识库</h1>
            {totals && (
              <p className="mt-1 text-[13.5px] text-muted">
                共 {total?.toLocaleString()} 条收藏 · 已精读 {totals.depth.deep.toLocaleString()} · 未精读 {totals.depth.coarse.toLocaleString()}
                {totals.depth.to_transcribe ? ` · 待转写 ${totals.depth.to_transcribe.toLocaleString()}` : ""}
                {processing ? ` · 处理中 ${processing.toLocaleString()}` : ""}
              </p>
            )}
          </div>
          <Button variant="outline" size="sm" onClick={addLink}><Plus /> 添加链接</Button>
        </header>

        <div className="relative mt-5">
          <Search className="pointer-events-none absolute left-3 top-1/2 size-4 -translate-y-1/2 text-faint" />
          <Input value={text} onChange={(e) => setText(e.target.value)} placeholder="用一句话搜索：比如「怎么管理多个 AI agent」" className="h-11 pl-9" />
          {text && <button type="button" aria-label="清除搜索" onClick={() => setText("")}
            className="absolute right-2 top-1/2 grid size-7 -translate-y-1/2 place-items-center rounded-md text-faint hover:bg-black/[0.05] hover:text-ink"><X className="size-4" /></button>}
        </div>

        <div className="mt-4 flex flex-wrap items-center gap-x-5 gap-y-2">
          <FilterGroup options={PLATFORM_FILTERS} value={platform} onChange={(v) => set("platform", v || null)} dot />
          {!q && <FilterGroup options={STATUS_FILTERS} value={status} onChange={(v) => set("status", v || null)} />}
          {topic && !q && (
            <span className="inline-flex items-center gap-1 rounded-full bg-accent-soft py-1 pl-3 pr-1 text-[13px] text-accent-ink">
              主题：{topicName || topic}
              <button type="button" aria-label="取消主题筛选" onClick={() => set("topic", null)} className="grid size-5 place-items-center rounded-full hover:bg-white/60"><X className="size-3" /></button>
            </span>
          )}
        </div>

        {q && <p className="mt-5 text-[13px] text-muted">「{q}」的相关收藏，按相关程度排列{search.data ? ` · ${items.length} 条` : ""}</p>}

        <div className="mt-3 -mx-3">
          {loading && Array.from({ length: 6 }).map((_, i) => (
            <div key={i} className="flex gap-4 px-3 py-3"><Skeleton className="h-[72px] w-[128px]" /><div className="flex-1 space-y-2"><Skeleton className="h-4 w-3/4" /><Skeleton className="h-3 w-1/3" /><Skeleton className="h-3 w-full" /></div></div>
          ))}
          {!loading && items.length === 0 && (
            <div className="px-3 py-16 text-center text-[14px] text-muted">{q ? "没有找到相关收藏，换个说法试试" : "这里还没有内容"}</div>
          )}
          {items.map((item) => <ItemRow key={item.id} item={item} onOpen={openItem} active={item.id === itemId} />)}
          <div ref={sentinel} />
          {!q && browse.isFetchingNextPage && <p className="py-4 text-center text-[13px] text-faint">加载中…</p>}
        </div>
      </div>
    </div>
  );
}

function FilterGroup({ options, value, onChange, dot }: {
  options: { value: string; label: string }[]; value: string; onChange: (v: string) => void; dot?: boolean;
}) {
  return (
    <div className="flex flex-wrap gap-1" role="group">
      {options.map((o) => (
        <button key={o.value} type="button" onClick={() => onChange(o.value)} aria-pressed={value === o.value}
          className={cn("inline-flex h-7 items-center gap-1.5 rounded-full px-3 text-[13px] text-muted hover:bg-black/[0.04] hover:text-ink",
            value === o.value && "bg-ink text-white hover:bg-ink hover:text-white")}>
          {dot && o.value && <i className="size-1.5 rounded-full" style={{ background: platformColor(o.value) }} />}
          {o.label}
        </button>
      ))}
    </div>
  );
}
