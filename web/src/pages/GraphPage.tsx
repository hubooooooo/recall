import { useEffect, useMemo, useRef, useState } from "react";
import { useSearchParams } from "react-router";
import { useQuery } from "@tanstack/react-query";
import { Lightbulb, LoaderCircle, Orbit, Search, X } from "lucide-react";
import { ProposalList } from "@/components/Proposals";
import { TopicContent } from "@/components/TopicContent";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Sheet } from "@/components/ui/sheet";
import { api, type Proposal, type TopicGraph } from "@/lib/api";
import type { TopicScene } from "@/lib/graph3d";
import { STAGE, buildModel, type Relation } from "@/lib/graphModel";

// three.js and the scene (about 1.5 MB) load on their own, after the page and its data are up.
const loadScene = () => import("@/lib/graph3d");
import { useMediaQuery } from "@/lib/useMediaQuery";
import { cn } from "@/lib/utils";

// The page's own controls, laid over the stage: translucent, so the scene shows through.
const CONTROL = "border-line-strong bg-panel/85 text-ink-2 backdrop-blur hover:bg-panel";

/** The knowledge graph: a 3D scene of topics (lib/graph3d) on its stage, with the reading panel beside it. */
export function GraphPage() {
  const [params, setParams] = useSearchParams();
  const selected = params.get("topic");
  const { data } = useQuery({ queryKey: ["map-graph"], queryFn: () => api<TopicGraph>("/map/graph"), staleTime: 300_000 });
  const { data: proposals } = useQuery({ queryKey: ["proposals"], queryFn: () => api<Proposal[]>("/proposals") });
  const container = useRef<HTMLDivElement>(null);
  const scene = useRef<TopicScene | null>(null);
  const current = useRef(selected);  // the selection as the scene's click handlers see it
  const [category, setCategory] = useState("");
  const categoryLatest = useRef(category);  // read when the scene arrives, which may be after a click
  categoryLatest.current = category;
  const [find, setFind] = useState("");
  const [showProposals, setShowProposals] = useState(false);
  const [unsupported, setUnsupported] = useState(false);
  const [reading, setReading] = useState(false);  // phones: the reading sheet covers the scene, so it opens on request
  const model = useMemo(() => (data ? buildModel(data) : null), [data]);
  // The scene is rebuilt only when the graph's shape changes (topics, their categories, which topics
  // connect). Deleting or confirming one saved item refreshes the counts, which must not throw the
  // camera back and recreate the WebGL context; the panel beside it always reads the latest model.
  const shape = useMemo(() => (data ? JSON.stringify([
    data.categories.map((c) => [c.code, c.topics.map((t) => t.id).sort((a, b) => a - b)]),
    data.links.map((l) => (l.a < l.b ? `${l.a}-${l.b}` : `${l.b}-${l.a}`)).sort(),
  ]) : ""), [data]);
  // eslint-disable-next-line react-hooks/exhaustive-deps
  const sceneModel = useMemo(() => model, [shape]);
  const wide = useMediaQuery("(min-width: 1024px)");

  const select = (id: string | null, replace = false) => {
    if (id === current.current) return;
    current.current = id;
    setParams((p) => {
      const n = new URLSearchParams(p);
      if (id) n.set("topic", id); else n.delete("topic");
      return n;
    }, { replace });
  };
  const selectLatest = useRef(select);  // the scene outlives renders: always call the newest one
  selectLatest.current = select;

  // One scene per graph; React state reaches it through its methods.
  const [sceneReady, setSceneReady] = useState(false);
  useEffect(() => {
    if (!sceneModel || !container.current) return;
    let gone = false;
    setSceneReady(false);
    loadScene().then(({ createTopicScene }) => {
      if (gone || !container.current) return;
      try {
        scene.current = createTopicScene(container.current, sceneModel, (id) => selectLatest.current(id));
      } catch {
        setUnsupported(true);  // no WebGL on this device
        return;
      }
      scene.current.setCategory(categoryLatest.current);
      scene.current.setSelected(current.current);
      setSceneReady(true);
    }, () => { if (!gone) setUnsupported(true); });
    return () => { gone = true; scene.current?.destroy(); scene.current = null; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sceneModel]);

  useEffect(() => {
    current.current = selected;
    scene.current?.setSelected(selected);
    if (!selected) setReading(false);
  }, [selected]);
  // The address can name a topic that is no longer on the map: drop it instead of showing an empty panel.
  useEffect(() => {
    if (model && selected && !model.relations.has(selected)) select(null, true);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [model, selected]);
  useEffect(() => { scene.current?.setCategory(category); }, [category]);

  const matches = useMemo(() => {
    const q = find.trim().toLowerCase();
    if (!q || !model) return [];
    return model.nodes.filter((t) => t.name.toLowerCase().includes(q)).slice(0, 8);
  }, [find, model]);

  const chosen = selected && model?.relations.has(selected) ? selected : null;
  const chosenNode = chosen ? model!.nodes.find((n) => n.id === chosen) : undefined;
  const panel = chosen && (
    <>
      <Relations key={chosen} list={model!.relations.get(chosen) || []} onOpen={(id) => select(id)} />
      <TopicContent id={Number(chosen)} compact />
    </>
  );

  return (
    <div className="relative flex h-full">
      <div className="graph3d relative min-w-0 flex-1 overflow-hidden" style={{ background: STAGE.background }}>
        {/* isolate: the scene gives its names z-indexes; keep them under the page's own controls */}
        <div ref={container} className="absolute inset-0 isolate" />
        {model && !sceneReady && !unsupported && (
          <div className="pointer-events-none absolute inset-0 flex items-center justify-center gap-2 text-[13.5px] text-muted">
            <LoaderCircle className="size-4 animate-spin text-accent" /> 正在加载 3D 图谱…
          </div>
        )}
        <div className="pointer-events-none absolute inset-x-0 top-0 flex flex-wrap items-start justify-between gap-3 p-4 sm:p-6">
          <div className="pointer-events-auto">
            <h1 className="text-[22px] font-semibold tracking-tight text-ink">知识图谱</h1>
            <p className="mt-0.5 text-[13px] text-muted">{model?.nodes.length ?? 0} 个主题 · 球越大收藏越多 · 线越深关联越强</p>
            <div className="mt-3 flex flex-wrap gap-1">
              <Chip active={!category} onClick={() => setCategory("")}>全部</Chip>
              {model?.categories.map((c) => (
                <Chip key={c.code} active={category === c.code} onClick={() => setCategory(category === c.code ? "" : c.code)}>
                  <i className="size-2 rounded-full" style={{ background: model.colors.get(c.code) }} />{c.name}
                </Chip>
              ))}
            </div>
          </div>
          <div className="pointer-events-auto flex items-start gap-2">
            {proposals && proposals.length > 0 && (
              <Button variant="outline" size="sm" onClick={() => setShowProposals(true)} className={CONTROL}><Lightbulb /> 整理建议 {proposals.length}</Button>
            )}
            <div className="relative w-56">
              <Search className="pointer-events-none absolute left-2.5 top-1/2 z-10 size-4 -translate-y-1/2 text-faint" />
              <Input value={find} onChange={(e) => setFind(e.target.value)} placeholder="找主题" className="h-8 bg-panel/90 pl-8 text-[14px]" />
              {matches.length > 0 && (
                <ul className="absolute right-0 top-9 z-10 w-full overflow-hidden rounded-xl border border-line bg-panel shadow-lg">
                  {matches.map((t) => (
                    <li key={t.id}>
                      <button type="button" onClick={() => { select(t.id); setFind(""); }}
                        className="block w-full truncate px-3 py-2 text-left text-[13.5px] hover:bg-black/[0.04]">{t.name}<span className="ml-1 text-faint">· {t.items}</span></button>
                    </li>
                  ))}
                </ul>
              )}
            </div>
          </div>
        </div>

        {!unsupported && model && !(chosenNode && !wide) && (
          <div className="pointer-events-none absolute inset-x-0 bottom-0 flex items-end justify-between gap-3 p-4 sm:p-6">
            <p className="text-[12px] text-faint">
              <span className="hidden md:inline">拖动旋转 · 滚轮缩放 · 点一个主题，看它和哪些主题有关联</span>
              <span className="md:hidden">单指旋转 · 双指缩放 · 点主题看关联</span>
            </p>
            <button type="button" onClick={() => { select(null); scene.current?.resetView(); }}
              className={cn("pointer-events-auto inline-flex h-8 shrink-0 items-center gap-1.5 whitespace-nowrap rounded-full border px-3 text-[13px]", CONTROL)}>
              <Orbit className="size-3.5" /> 回到全景
            </button>
          </div>
        )}
        {!data && <div className="absolute inset-0 grid place-items-center text-[14px] text-muted">正在排布主题…</div>}
        {unsupported && model && <PlainList model={model} onOpen={(id) => select(id)} />}
      </div>

      {panel && wide && (
        <aside className="scroll-quiet w-[440px] shrink-0 overflow-y-auto border-l border-line bg-panel p-6">
          <div className="mb-3 flex justify-end">
            <button type="button" aria-label="关闭" onClick={() => select(null)} className="grid size-8 place-items-center rounded-full text-muted hover:bg-sidebar hover:text-ink"><X className="size-4" /></button>
          </div>
          {panel}
        </aside>
      )}
      {!wide && chosenNode && !reading && (
        <div className="absolute inset-x-3 bottom-3 rounded-2xl border border-white/10 bg-panel p-4 shadow-[0_12px_40px_rgba(0,0,0,.45)]">
          <div className="flex items-start gap-2">
            <i className="mt-1.5 size-2.5 shrink-0 rounded-full" style={{ background: chosenNode.color }} />
            <div className="min-w-0 flex-1">
              <h2 className="truncate text-[16px] font-semibold text-ink">{chosenNode.name}</h2>
              <p className="text-[12.5px] text-muted">{chosenNode.items} 条收藏 · {model!.relations.get(chosen!)?.length ?? 0} 个关联主题</p>
            </div>
            <button type="button" aria-label="取消选中" onClick={() => select(null)} className="grid size-8 shrink-0 place-items-center rounded-full text-muted hover:bg-sidebar"><X className="size-4" /></button>
          </div>
          {chosenNode.description && <p className="mt-2 line-clamp-2 text-[13.5px] leading-relaxed text-ink-2">{chosenNode.description}</p>}
          <Button size="sm" className="mt-3 w-full" onClick={() => setReading(true)}>查看关联和内容</Button>
        </div>
      )}
      {!wide && (
        <Sheet open={!!panel && reading} onOpenChange={(o) => !o && setReading(false)} title="主题">
          <div className="scroll-quiet flex-1 overflow-y-auto px-5 pb-8 pt-14">{panel}</div>
        </Sheet>
      )}
      <Sheet open={showProposals} onOpenChange={setShowProposals} title="主题整理建议">
        <div className="scroll-quiet flex-1 overflow-y-auto px-5 pb-8 pt-14">
          <h2 className="text-[18px] font-semibold">主题整理建议</h2>
          <p className="mt-1 text-[13px] text-muted">每周根据收藏自动提出，采纳后才会改动；忽略的不会再提。</p>
          <div className="mt-3">{proposals && <ProposalList proposals={proposals} />}</div>
        </div>
      </Sheet>
    </div>
  );
}

/** The selected topic's connections as a list: the same lines the scene lights up, readable as text. */
function Relations({ list, onOpen }: { list: Relation[]; onOpen: (id: string) => void }) {
  const [all, setAll] = useState(false);
  const strongest = list[0]?.weight || 1;
  return (
    <section className="mb-5 rounded-[var(--radius-card)] border border-line bg-bg p-4">
      <h3 className="px-2 text-[13px] font-medium text-faint">关联主题{list.length ? ` · ${list.length} 个` : ""}</h3>
      {list.length === 0 && <p className="mt-1.5 px-2 text-[13.5px] text-muted">这个主题暂时还没有和别的主题连上。</p>}
      <ul className="mt-1.5">
        {(all ? list : list.slice(0, 6)).map((r) => (
          <li key={r.id}>
            <button type="button" onClick={() => onOpen(r.id)} className="flex w-full items-center gap-2.5 rounded-lg px-2 py-1.5 text-left hover:bg-black/[0.04]">
              <i className="size-2 shrink-0 rounded-full" style={{ background: r.color }} />
              <span className="min-w-0 flex-1 truncate text-[14px] text-ink">{r.name}</span>
              <span className="h-1.5 w-16 shrink-0 overflow-hidden rounded-full bg-line">
                <i className="block h-full rounded-full bg-accent" style={{ width: `${Math.max(8, (r.weight / strongest) * 100)}%` }} />
              </span>
              <span className="w-7 shrink-0 text-right text-[12.5px] tabular-nums text-muted">{r.weight}</span>
            </button>
          </li>
        ))}
      </ul>
      {list.length > 6 && (
        <button type="button" onClick={() => setAll(!all)} className="mt-1 px-2 text-[12.5px] text-accent-ink hover:underline">
          {all ? "收起" : `显示全部 ${list.length} 个`}
        </button>
      )}
      {list.length > 0 && <p className="mt-2 px-2 text-[12px] leading-relaxed text-faint">数字是两个主题之间的关联数：互相关联的收藏，加上同时属于两边的收藏。点一个主题可以跳过去。</p>}
    </section>
  );
}

/** Without WebGL there is no scene: the topics as plain lists, so the page still leads somewhere. */
function PlainList({ model, onOpen }: { model: ReturnType<typeof buildModel>; onOpen: (id: string) => void }) {
  return (
    <div className="scroll-quiet absolute inset-0 overflow-y-auto px-4 pb-10 pt-36 sm:px-6">
      <p className="text-[13.5px] text-muted">这台设备的浏览器不支持 3D 显示，下面按大类列出主题。</p>
      {model.categories.map((c) => (
        <section key={c.code} className="mt-5">
          <h2 className="text-[14px] font-medium" style={{ color: model.colors.get(c.code) }}>{c.name}</h2>
          <div className="mt-2 flex flex-wrap gap-1.5">
            {model.nodes.filter((n) => n.category === c.code).sort((a, b) => b.items - a.items).map((n) => (
              <button key={n.id} type="button" onClick={() => onOpen(n.id)}
                className={cn("rounded-full border px-3 py-1 text-[13px]", CONTROL)}>{n.name} · {n.items}</button>
            ))}
          </div>
        </section>
      ))}
    </div>
  );
}

function Chip({ active, onClick, children }: { active: boolean; onClick: () => void; children: React.ReactNode }) {
  return (
    <button type="button" onClick={onClick} aria-pressed={active}
      className={cn("inline-flex h-7 items-center gap-1.5 rounded-full border px-3 text-[13px]",
        active ? "border-ink bg-ink text-white" : "border-line bg-panel/85 text-muted backdrop-blur hover:text-ink")}>
      {children}
    </button>
  );
}
