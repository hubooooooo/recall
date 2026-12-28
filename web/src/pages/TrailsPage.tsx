import { useEffect, useMemo, useRef, useState } from "react";
import { Link, useParams, useSearchParams } from "react-router";
import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { ArrowLeft, ArrowUpDown, ChevronRight, CornerLeftDown, CornerLeftUp, Eye, EyeOff } from "lucide-react";
import { Cover } from "@/components/Cover";
import { Page, PageHeader } from "@/components/PageHeader";
import { Badge, PlatformMark } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { api, query, type FeedItem, type FeedLink, type Item, type TopicMap, type TopicTrail, type TrailFeed, type TrailItem } from "@/lib/api";
import { useItemParam } from "@/lib/useItemParam";
import { RELATIONS, appearedAt, clip, cn, fullDate, when, yearMonth } from "@/lib/utils";

const PAGE = 12;
const TOPICS_SHOWN = 14;
const TOPICS_SHOWN_NARROW = 6;  // phones: the list of what was read comes sooner
const FRESH_DAYS = 14;
const LOOSE_DEFAULT = 40;  // what the server includes unless asked for more (app.brain.trails.LOOSE_PER_TOPIC)
const ALL_LOOSE = 400;

const relation = (code: string) => RELATIONS[code] || { name: code, tone: "muted" as const };

/** Saved now (shared or synced) and recently: worth pointing out on a trail. Imports are old favourites. */
const isFresh = (item: Item) => !!item.via && item.via !== "import" && !!item.collected_at
  && Date.now() - new Date(item.collected_at).getTime() < FRESH_DAYS * 86400000;

const coverSize = (item: Item, wide: string, tall: string) => (item.platform === "douyin" ? tall : wide);

// ---------------------------------------------------------------- /app/trails

/** What the latest items continue, and the way into each topic's trail. */
export function TrailsPage() {
  const [params, setParams] = useSearchParams();
  const scope = params.get("scope") === "all" ? "all" : "new";
  const [itemId, openItem] = useItemParam();
  const [allTopics, setAllTopics] = useState(false);
  const feed = useInfiniteQuery({
    queryKey: ["trail-feed", scope],
    queryFn: ({ pageParam }) => api<TrailFeed>(`/trails/recent${query({ scope, limit: PAGE, offset: pageParam })}`),
    initialPageParam: 0,
    getNextPageParam: (last) => last.next_offset ?? undefined,
    staleTime: 60_000,
  });
  const { data: map } = useQuery({ queryKey: ["map"], queryFn: () => api<TopicMap>("/map"), staleTime: 300_000 });
  const topics = useMemo(() => (map?.categories || []).flatMap((c) => c.topics).filter((t) => t.item_count >= 2)
    .sort((a, b) => b.item_count - a.item_count), [map]);
  const items = feed.data?.pages.flatMap((p) => p.items) || [];
  const setScope = (value: string) => setParams((p) => {
    const n = new URLSearchParams(p);
    if (value === "all") n.set("scope", "all"); else n.delete("scope");
    return n;
  }, { replace: true });

  return (
    <Page>
      <PageHeader title="脉络" subtitle="新收录的内容接着哪些旧内容；每个主题按时间连成一条线" />

      {topics.length > 0 && (
        <section className="mt-6">
          <h2 className="text-[13px] font-medium text-faint">按主题看脉络</h2>
          <div className="mt-2 flex flex-wrap gap-1.5">
            {(allTopics ? topics : topics.slice(0, TOPICS_SHOWN)).map((t, n) => (
              <Link key={t.id} to={`/app/trails/${t.id}`}
                className={cn("h-8 items-center gap-1.5 rounded-full border border-line bg-panel px-3 text-[13.5px] text-ink-2 hover:border-line-strong hover:text-ink",
                  !allTopics && n >= TOPICS_SHOWN_NARROW ? "hidden sm:inline-flex" : "inline-flex")}>
                {t.name}<span className="text-[12px] text-faint">{t.item_count}</span>
              </Link>
            ))}
            {topics.length > TOPICS_SHOWN && (
              <button type="button" onClick={() => setAllTopics(!allTopics)} className="h-8 px-2 text-[13px] text-accent-ink hover:underline">
                {allTopics ? "收起" : `全部 ${topics.length} 个主题`}
              </button>
            )}
          </div>
        </section>
      )}

      <section className="mt-8">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 className="text-[13px] font-medium text-faint">最近读完的内容，各自接上了什么</h2>
          <div className="flex gap-1" role="group">
            {[{ value: "new", label: "新收录" }, { value: "all", label: "加上补读的旧收藏" }].map((o) => (
              <button key={o.value} type="button" onClick={() => setScope(o.value)} aria-pressed={scope === o.value}
                className={cn("inline-flex h-7 items-center rounded-full px-3 text-[13px] text-muted hover:bg-black/[0.04] hover:text-ink",
                  scope === o.value && "bg-ink text-white hover:bg-ink hover:text-white")}>{o.label}</button>
            ))}
          </div>
        </div>
        <div className="mt-3 space-y-3">
          {feed.isLoading && [0, 1, 2].map((i) => <Skeleton key={i} className="h-36 w-full" />)}
          {feed.error && <p className="py-10 text-center text-[14px] text-muted">{(feed.error as Error).message}</p>}
          {!feed.isLoading && !feed.error && items.length === 0 && (
            <p className="py-12 text-center text-[14px] text-muted">
              {scope === "new" ? "还没有读完的新收录。分享或同步来的内容读完后会出现在这里。" : "还没有精读过的内容。"}
            </p>
          )}
          {items.map((item) => <FeedCard key={item.id} item={item} onOpen={openItem} active={item.id === itemId} />)}
        </div>
        {feed.hasNextPage && (
          <div className="mt-4 text-center">
            <Button variant="outline" size="sm" disabled={feed.isFetchingNextPage} onClick={() => feed.fetchNextPage()}>
              {feed.isFetchingNextPage ? "加载中…" : "再看一些"}
            </Button>
          </div>
        )}
      </section>
    </Page>
  );
}

function FeedCard({ item, onOpen, active }: { item: FeedItem; onOpen: (id: number) => void; active: boolean }) {
  const linked = item.prev_count + item.next_count;
  return (
    <article className={cn("rounded-[var(--radius-card)] border border-line bg-panel p-4", active && "border-accent/60")}>
      <button type="button" onClick={() => onOpen(item.id)} className="group flex w-full gap-3.5 text-left">
        <Cover item={item} className={cn("shrink-0", coverSize(item, "h-[60px] w-[106px]", "h-[72px] w-[54px]"))} />
        <div className="min-w-0 flex-1">
          <div className="line-clamp-2 text-[15px] font-medium leading-snug text-ink group-hover:text-accent-ink">{item.title || item.canonical_url}</div>
          <div className="mt-1 flex flex-wrap items-center gap-x-2.5 gap-y-1 text-xs text-muted">
            <PlatformMark platform={item.platform} />
            {item.author && <span className="max-w-40 truncate">{item.author}</span>}
            {item.published_at && <span>{fullDate(item.published_at)}发布</span>}
            {item.via === "import" ? <span>{when(item.read_at)}精读</span> : <span>{when(item.collected_at)}收藏</span>}
            {item.via === "import" ? <Badge tone="outline">旧收藏</Badge> : <Badge tone="accent">新收录</Badge>}
          </div>
        </div>
      </button>
      {linked === 0 ? (
        <p className="mt-3 text-[13.5px] text-muted">还没有接上别的内容。</p>
      ) : (
        <div className="mt-3.5 space-y-3.5">
          {item.prev.length > 0 && <Side title={`接着 ${item.prev_count} 条更早的内容`} links={item.prev} total={item.prev_count} onOpen={onOpen} />}
          {item.next.length > 0 && <Side title={`后面有 ${item.next_count} 条接着它`} links={item.next} total={item.next_count} onOpen={onOpen} />}
        </div>
      )}
      {item.trail_topic && linked > 0 && (
        <Link to={`/app/trails/${item.trail_topic.id}?focus=${item.id}`}
          className="mt-3 inline-flex items-center gap-0.5 text-[13px] text-accent-ink hover:underline">
          在「{item.trail_topic.name}」的脉络里看<ChevronRight className="size-3.5" />
        </Link>
      )}
    </article>
  );
}

function Side({ title, links, total, onOpen }: { title: string; links: FeedLink[]; total: number; onOpen: (id: number) => void }) {
  return (
    <div>
      <h3 className="text-[12px] font-medium text-faint">{title}</h3>
      <ul className="mt-1.5 space-y-2.5 border-l-2 border-line pl-3">
        {links.map((l) => {
          const rel = relation(l.relation);
          return (
            <li key={l.link_id}>
              <button type="button" onClick={() => onOpen(l.item.id)} className="group block w-full text-left">
                <div className="flex items-center gap-2">
                  <Badge tone={rel.tone} className="shrink-0">{rel.name}</Badge>
                  <span className="min-w-0 flex-1 truncate text-[14px] text-ink group-hover:text-accent-ink">{l.item.title || l.item.canonical_url}</span>
                  <span className="shrink-0 text-[12px] tabular-nums text-faint">{yearMonth(appearedAt(l.item))}</span>
                </div>
                {l.rationale_zh && <p className="mt-0.5 line-clamp-2 text-[13px] leading-relaxed text-muted">{l.rationale_zh}</p>}
              </button>
            </li>
          );
        })}
      </ul>
      {total > links.length && <p className="mt-1.5 pl-3.5 text-[12.5px] text-faint">还有 {total - links.length} 条，点开这条收藏能看全</p>}
    </div>
  );
}

// ---------------------------------------------------------------- /app/trails/:topicId

const COLUMNS = "grid grid-cols-[3.5rem_0.75rem_minmax(0,1fr)] gap-x-2 sm:grid-cols-[4.5rem_0.75rem_minmax(0,1fr)] sm:gap-x-3.5";

/** One topic as a line through time: every item where it appeared, and the earlier items it continues. */
export function TrailPage() {
  const { topicId = "" } = useParams();
  const [params] = useSearchParams();
  const focus = /^\d+$/.test(params.get("focus") || "") ? Number(params.get("focus")) : null;
  const [itemId, openItem] = useItemParam();
  const [allLoose, setAllLoose] = useState(false);  // every not-deep-read item hanging on, not just the closest
  const [showLoose, setShowLoose] = useState(true);
  const { data, isLoading, error } = useQuery({
    queryKey: ["trail", topicId, allLoose],
    queryFn: () => api<TopicTrail>(`/topics/${topicId}/trail${query({ loose_limit: allLoose ? ALL_LOOSE : null })}`),
    staleTime: 60_000,
    // Asking for all of them keeps the page in place; another topic starts from its own loading state.
    placeholderData: (previous, last) => (last?.queryKey[1] === topicId ? previous : undefined),
  });
  const [newestFirst, setNewestFirst] = useState(false);
  const [lit, setLit] = useState<number | null>(focus);
  const nodes = useRef(new Map<number, HTMLElement>());
  const jump = (id: number) => {
    setLit(id);
    nodes.current.get(id)?.scrollIntoView({ behavior: "smooth", block: "center" });
  };
  const ready = !!data;
  useEffect(() => {  // arriving from an item: start at that item
    setLit(focus);
    if (ready && focus !== null) nodes.current.get(focus)?.scrollIntoView({ block: "center" });
  }, [ready, focus, topicId]);

  if (isLoading) return <Page><div className="space-y-3"><Skeleton className="h-7 w-1/2" /><Skeleton className="h-24 w-full" /><Skeleton className="h-24 w-full" /></div></Page>;
  if (error || !data) return <Page><p className="text-muted">{(error as Error)?.message || "没有这个主题"}</p></Page>;

  const { topic } = data;
  const titles = new Map(data.items.map((i) => [i.id, i.title || i.canonical_url]));
  const read = data.items.filter((i) => !i.loose);
  const looseShown = data.loose ?? 0, looseTotal = data.loose_total ?? 0;
  const visible = showLoose ? data.items : read;
  const ordered = newestFirst ? [...visible].reverse() : visible;
  const first = appearedAt(visible[0] || {}), last = appearedAt(visible[visible.length - 1] || {});
  let year = 0;
  return (
    <Page>
      <Link to="/app/trails" className="inline-flex items-center gap-1 text-[13px] text-muted hover:text-ink"><ArrowLeft className="size-3.5" /> 脉络</Link>
      <div className="mt-3 flex flex-wrap items-center gap-x-2.5 gap-y-1 text-[13px] text-muted">
        {data.category && <Badge>{data.category.name}</Badge>}
        <span>{read.length} 条精读</span>
        {looseTotal > 0 && <span>{looseTotal} 条未精读</span>}
        {first && last && <span>{yearMonth(first)} 至 {yearMonth(last)}</span>}
        <span>{data.links} 处前后关联</span>
      </div>
      <h1 className="mt-2 text-[26px] font-semibold tracking-tight text-ink">{topic.name}</h1>
      {topic.description && <p className="mt-1 text-[14px] leading-relaxed text-muted">{topic.description}</p>}
      <div className="mt-3 flex flex-wrap items-center gap-2">
        <Button size="sm" variant="outline" onClick={() => setNewestFirst(!newestFirst)}><ArrowUpDown /> {newestFirst ? "从晚到早" : "从早到晚"}</Button>
        {looseTotal > 0 && (
          <Button size="sm" variant={showLoose ? "soft" : "outline"} aria-pressed={showLoose} onClick={() => setShowLoose(!showLoose)}>
            {showLoose ? <Eye /> : <EyeOff />} 未精读的
          </Button>
        )}
        <Link to={`/app/topics/${topic.id}`} className="inline-flex h-8 items-center px-2 text-[13px] text-accent-ink hover:underline">打开主题页 →</Link>
      </div>
      {looseTotal > 0 && showLoose && (
        <p className="mt-3 rounded-lg bg-sidebar px-3 py-2 text-[13px] leading-relaxed text-muted">
          虚线框里是还没精读的收藏，只按相似度挂在这里，和前后内容的关系没有判断过；点开可以让它现在精读。
          {looseShown < looseTotal ? (
            <> 这里是最相近的 {looseShown} 条，共 {looseTotal} 条。
              <button type="button" onClick={() => setAllLoose(true)} className="ml-1 text-accent-ink hover:underline">全部显示</button></>
          ) : allLoose && looseTotal > LOOSE_DEFAULT ? (
            <button type="button" onClick={() => setAllLoose(false)} className="ml-1 text-accent-ink hover:underline">只看最相近的</button>
          ) : null}
        </p>
      )}

      {data.items.length === 0 && <p className="mt-10 text-center text-[14px] text-muted">这个主题下还没有内容。</p>}
      <ol className="mt-7">
        {ordered.map((item) => {
          const at = appearedAt(item);
          const itemYear = at ? new Date(at).getFullYear() : 0;
          const header = itemYear !== year;
          year = itemYear;
          return (
            <li key={item.id} ref={(el) => { if (el) nodes.current.set(item.id, el); else nodes.current.delete(item.id); }}>
              {header && itemYear > 0 && (
                <div className={COLUMNS}>
                  <div className="pb-2 pt-1 text-right text-[13px] font-medium tabular-nums text-ink">{itemYear}</div>
                  <Rail /><div />
                </div>
              )}
              {item.loose ? (
                <LooseNode item={item} titles={titles} lit={lit === item.id} open={itemId === item.id} onOpen={openItem} onJump={jump} />
              ) : (
                <TrailNode item={item} titles={titles} newestFirst={newestFirst} lit={lit === item.id} open={itemId === item.id}
                  onOpen={openItem} onJump={jump} />
              )}
            </li>
          );
        })}
      </ol>
    </Page>
  );
}

function Rail({ dot, lit, hollow }: { dot?: boolean; lit?: boolean; hollow?: boolean }) {
  return (
    <div className="relative">
      <span className="absolute inset-y-0 left-1/2 w-px -translate-x-1/2 bg-line-strong" />
      {dot && <span className={cn("absolute left-1/2 -translate-x-1/2 rounded-full ring-[3px] ring-bg",
        hollow ? "top-[14px] size-[9px] border-[1.5px] border-faint bg-bg" : "top-[18px] size-[9px] bg-ink-2",
        lit && (hollow ? "border-accent" : "bg-accent"))} />}
    </div>
  );
}

/** An item that was not deep-read: on the trail by similarity alone, so it shows what it is near, not what it continues. */
function LooseNode({ item, titles, lit, open, onOpen, onJump }: {
  item: TrailItem; titles: Map<number, string>; lit: boolean; open: boolean; onOpen: (id: number) => void; onJump: (id: number) => void;
}) {
  const at = appearedAt(item);
  const date = at ? new Date(at) : null;
  const near = item.near?.[0];
  return (
    <div className={COLUMNS}>
      <div className="whitespace-nowrap pt-2.5 text-right text-[11.5px] tabular-nums text-faint sm:text-[12.5px]">{date ? `${date.getMonth() + 1}月${date.getDate()}日` : ""}</div>
      <Rail dot hollow lit={lit} />
      <div className="pb-4">
        <button type="button" onClick={() => onOpen(item.id)}
          className={cn("group block w-full rounded-xl border border-dashed border-line-strong px-3.5 py-2 text-left transition-colors hover:bg-panel",
            lit && "border-accent/70 bg-accent-soft/40", open && "border-accent/70")}>
          <span className="line-clamp-1 text-[14px] leading-snug text-ink-2 group-hover:text-accent-ink">{item.title || item.canonical_url}</span>
          <span className="mt-1 flex flex-wrap items-center gap-x-2.5 gap-y-1 text-xs text-muted">
            <PlatformMark platform={item.platform} />
            {item.author && <span className="max-w-40 truncate">{item.author}</span>}
            <Badge tone="outline">未精读</Badge>
          </span>
        </button>
        {near && titles.has(near.item_id) && (
          <button type="button" onClick={() => onJump(near.item_id)} className="mt-1 block pl-1 text-left text-[12.5px] leading-relaxed text-muted hover:text-accent-ink">
            和《{clip(titles.get(near.item_id), 30)}》相近
          </button>
        )}
      </div>
    </div>
  );
}

function TrailNode({ item, titles, newestFirst, lit, open, onOpen, onJump }: {
  item: TrailItem; titles: Map<number, string>; newestFirst: boolean; lit: boolean; open: boolean;
  onOpen: (id: number) => void; onJump: (id: number) => void;
}) {
  const [all, setAll] = useState(false);
  const at = appearedAt(item);
  const date = at ? new Date(at) : null;
  const shown = all ? item.prev : item.prev.slice(0, 2);
  const Corner = newestFirst ? CornerLeftDown : CornerLeftUp;
  const continues = item.prev.length > 0 && (
    <div className={COLUMNS}>
      <div /><Rail />
      <div className={cn("space-y-1.5", newestFirst ? "pb-4 pt-0.5" : "pb-2 pt-0.5")}>
        {shown.map((p) => {
          const rel = relation(p.relation);
          return (
            <button key={p.link_id} type="button" onClick={() => onJump(p.item_id)} className="group flex w-full items-start gap-1.5 text-left">
              <Corner className="mt-[3px] size-3.5 shrink-0 text-faint" />
              <span className="min-w-0 text-[13px] leading-relaxed">
                <span className="text-muted">接着</span>
                <span className="text-ink-2 group-hover:text-accent-ink">《{clip(titles.get(p.item_id), 30)}》</span>
                <Badge tone={rel.tone} className="ml-1 align-[1px]">{rel.name}</Badge>
                {p.rationale_zh && <span className="block text-muted">{p.rationale_zh}</span>}
              </span>
            </button>
          );
        })}
        {item.prev.length > 2 && (
          <button type="button" onClick={() => setAll(!all)} className="pl-5 text-[12.5px] text-accent-ink hover:underline">
            {all ? "收起" : `还接着另外 ${item.prev.length - 2} 条`}
          </button>
        )}
      </div>
    </div>
  );
  return (
    <>
      {!newestFirst && continues}
      <div className={COLUMNS}>
        <div className="whitespace-nowrap pt-3.5 text-right text-[11.5px] tabular-nums text-muted sm:pt-3 sm:text-[12.5px]">{date ? `${date.getMonth() + 1}月${date.getDate()}日` : ""}</div>
        <Rail dot lit={lit} />
        <div className={cn(newestFirst && item.prev.length > 0 ? "pb-1.5" : "pb-5")}>
          <button type="button" onClick={() => onOpen(item.id)}
            className={cn("group flex w-full gap-3 rounded-[var(--radius-card)] border border-line bg-panel px-3.5 py-3 text-left transition-colors hover:border-line-strong",
              lit && "border-accent/70 bg-accent-soft/40 hover:border-accent/70", open && "border-accent/70")}>
            <Cover item={item} className={cn("hidden shrink-0 sm:block", coverSize(item, "h-[54px] w-24", "h-16 w-12"))} />
            <span className="block min-w-0 flex-1">
              <span className="line-clamp-2 text-[15px] font-medium leading-snug text-ink group-hover:text-accent-ink">{item.title || item.canonical_url}</span>
              <span className="mt-1 flex flex-wrap items-center gap-x-2.5 gap-y-1 text-xs text-muted">
                <PlatformMark platform={item.platform} />
                {item.author && <span className="max-w-40 truncate">{item.author}</span>}
                {isFresh(item) && <Badge tone="accent">新收录</Badge>}
                {item.depth === "coarse" && item.stage === "coarse" && <Badge tone="outline">{item.needs_transcript ? "待转写" : "未精读"}</Badge>}
                {item.outdated_status && <Badge tone="warn">可能过时</Badge>}
              </span>
              {item.summary_zh && <span className="mt-1.5 line-clamp-2 text-[13.5px] leading-relaxed text-ink-2">{item.summary_zh}</span>}
            </span>
          </button>
          {item.outside > 0 && <p className="mt-1 pl-1 text-[12px] text-faint">另有 {item.outside} 处关联在别的主题里，点开能看到</p>}
        </div>
      </div>
      {newestFirst && continues}
    </>
  );
}
