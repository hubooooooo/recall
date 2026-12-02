import { useEffect, useMemo, useRef, useState } from "react";
import { useSearchParams } from "react-router";
import { useQuery } from "@tanstack/react-query";
import Graph from "graphology";
import Sigma from "sigma";
import forceAtlas2 from "graphology-layout-forceatlas2";
import { Lightbulb, Search, X } from "lucide-react";
import { ProposalList } from "@/components/Proposals";
import { TopicContent } from "@/components/TopicContent";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Sheet } from "@/components/ui/sheet";
import { api, type Proposal, type TopicGraph } from "@/lib/api";
import { useMediaQuery } from "@/lib/useMediaQuery";
import { cn } from "@/lib/utils";

const CATEGORY_COLORS: Record<string, string> = { ai: "#4B57D6", growth: "#1F8A6A", life: "#D06A3B", edu: "#9A55C9" };
const SPARE = ["#C2457A", "#3D7EA6", "#9C8A2E", "#5B6B7F"];
const EDGES_PER_TOPIC = 3;

// Seeded starting positions: the same data lays out the same way every time.
function seeded(seed: number) {
  let a = seed >>> 0;
  return () => { a = (a + 0x6d2b79f5) >>> 0; let t = Math.imul(a ^ (a >>> 15), a | 1); t ^= t + Math.imul(t ^ (t >>> 7), t | 61); return ((t ^ (t >>> 14)) >>> 0) / 4294967296; };
}

function buildGraph(data: TopicGraph) {
  const graph = new Graph();
  const colors = new Map(data.categories.map((c, i) => [c.code, CATEGORY_COLORS[c.code] || SPARE[i % SPARE.length]]));
  data.categories.forEach((cat, ci) => {
    const angle = (ci / Math.max(1, data.categories.length)) * Math.PI * 2;
    for (const t of cat.topics) {
      const r = seeded(t.id * 2654435761);
      graph.addNode(String(t.id), {
        label: t.name, size: 4 + Math.sqrt(t.item_count) * 2.6, color: colors.get(cat.code),
        x: Math.cos(angle) * 10 + (r() - 0.5) * 6, y: Math.sin(angle) * 10 + (r() - 0.5) * 6,
        category: cat.code, items: t.item_count, recent: t.new_7d,
      });
    }
  });
  // Only each topic's strongest connections (a backbone): drawing all of them makes a hairball.
  const kept = new Map<string, number>();
  const perNode = new Map<number, typeof data.links>();
  for (const l of data.links) {
    if (l.weight < 2) continue;
    for (const n of [l.a, l.b]) perNode.set(n, [...(perNode.get(n) || []), l]);
  }
  for (const links of perNode.values()) {
    links.sort((x, y) => y.weight - x.weight).slice(0, EDGES_PER_TOPIC).forEach((l) => kept.set(`${l.a}-${l.b}`, l.weight));
  }
  for (const [key, weight] of kept) {
    const [a, b] = key.split("-");
    if (graph.hasNode(a) && graph.hasNode(b) && !graph.hasEdge(a, b)) {
      graph.addEdge(a, b, { size: Math.min(3, 0.5 + Math.log2(weight) * 0.45), color: "#DEDBD3", weight });
    }
  }
  forceAtlas2.assign(graph, { iterations: 400, settings: { ...forceAtlas2.inferSettings(graph), gravity: 0.6, scalingRatio: 12, slowDown: 2, barnesHutOptimize: false } });
  return { graph, colors };
}

export function GraphPage() {
  const [params, setParams] = useSearchParams();
  const selected = params.get("topic");
  const { data } = useQuery({ queryKey: ["map-graph"], queryFn: () => api<TopicGraph>("/map/graph"), staleTime: 300_000 });
  const { data: proposals } = useQuery({ queryKey: ["proposals"], queryFn: () => api<Proposal[]>("/proposals") });
  const container = useRef<HTMLDivElement>(null);
  const sigmaRef = useRef<Sigma | null>(null);
  const state = useRef({ hovered: null as string | null, selected: selected as string | null, category: "" });
  const [category, setCategory] = useState("");
  const [find, setFind] = useState("");
  const [showProposals, setShowProposals] = useState(false);
  const built = useMemo(() => (data ? buildGraph(data) : null), [data]);
  const wide = useMediaQuery("(min-width: 1024px)");

  // Read the current selection from the ref: the renderer's click handlers outlive this render.
  const select = (id: string | null, replace = false) => {
    if (id === state.current.selected) return;
    state.current.selected = id;
    setParams((p) => {
      const n = new URLSearchParams(p);
      if (id) n.set("topic", id); else n.delete("topic");
      return n;
    }, { replace });
  };

  // The renderer: one per graph; React state reaches it through refs and refresh().
  useEffect(() => {
    if (!built || !container.current) return;
    const { graph } = built;
    const neighbours = (node: string) => new Set([node, ...graph.neighbors(node)]);
    // A selected topic can vanish from the graph (merged away, or emptied): never focus a missing node.
    const focusOf = (s: typeof state.current) => s.hovered || (s.selected && graph.hasNode(s.selected) ? s.selected : null);
    const sigma = new Sigma(graph, container.current, {
      settings: { labelRenderedSizeThreshold: 9, labelDensity: 0.8, minCameraRatio: 0.08, maxCameraRatio: 3, stagePadding: 40 },
      nodeReducer: (node, display) => {
        const s = state.current;
        const focus = focusOf(s);
        const attrs = graph.getNodeAttributes(node);
        const out: Partial<typeof display> = {};
        if (s.category && attrs.category !== s.category) return { color: "#E9E7E1", label: null, zIndex: 0 };
        if (focus) {
          const near = neighbours(focus);
          if (!near.has(node)) { out.color = "#E4E2DC"; out.label = null; out.zIndex = 0; }
          else { out.zIndex = 2; out.labelVisibility = "visible"; }
          if (node === focus) { out.highlighted = true; out.zIndex = 3; }
        }
        return out;
      },
      edgeReducer: (edge, display) => {
        const s = state.current;
        const focus = focusOf(s);
        const [a, b] = graph.extremities(edge);
        if (s.category && (graph.getNodeAttribute(a, "category") !== s.category || graph.getNodeAttribute(b, "category") !== s.category)) {
          return { visibility: "hidden" };
        }
        if (focus) return a === focus || b === focus ? { color: "#8E93D9", zIndex: 1 } : { visibility: "hidden" };
        return display;
      },
    });
    sigma.on("enterNode", ({ node }) => { state.current.hovered = node; container.current!.style.cursor = "pointer"; sigma.refresh(); });
    sigma.on("leaveNode", () => { state.current.hovered = null; container.current!.style.cursor = ""; sigma.refresh(); });
    sigma.on("clickNode", ({ node }) => select(node));
    sigma.on("clickStage", () => select(null));
    sigmaRef.current = sigma;
    return () => { sigma.kill(); sigmaRef.current = null; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [built]);

  useEffect(() => { state.current.selected = selected; sigmaRef.current?.refresh(); }, [selected]);
  // The address can name a topic that is no longer on the map: drop it instead of showing an empty panel.
  useEffect(() => {
    if (built && selected && !built.graph.hasNode(selected)) select(null, true);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [built, selected]);
  useEffect(() => { state.current.category = category; sigmaRef.current?.refresh(); }, [category]);

  const flyTo = (node: string) => {
    const sigma = sigmaRef.current;
    const pos = sigma?.getNodeDisplayData(node);
    if (sigma && pos) sigma.getCamera().animate({ x: pos.x, y: pos.y, ratio: 0.45 }, { duration: 500 });
  };
  const matches = useMemo(() => {
    const q = find.trim().toLowerCase();
    if (!q || !data) return [];
    return data.categories.flatMap((c) => c.topics).filter((t) => t.name.toLowerCase().includes(q)).slice(0, 8);
  }, [find, data]);

  const topicCount = data?.categories.reduce((n, c) => n + c.topics.length, 0) || 0;
  return (
    <div className="relative flex h-full">
      <div className="relative min-w-0 flex-1">
        <div ref={container} className="absolute inset-0" />
        <div className="pointer-events-none absolute inset-x-0 top-0 flex flex-wrap items-start justify-between gap-3 p-4 sm:p-6">
          <div className="pointer-events-auto">
            <h1 className="text-[22px] font-semibold tracking-tight">知识图谱</h1>
            <p className="mt-0.5 text-[13px] text-muted">{topicCount} 个主题 · 圆点越大收藏越多 · 连线是每个主题关联最多的几个主题</p>
            <div className="mt-3 flex flex-wrap gap-1">
              <Chip active={!category} onClick={() => setCategory("")}>全部</Chip>
              {data?.categories.filter((c) => c.topics.length).map((c) => (
                <Chip key={c.code} active={category === c.code} onClick={() => setCategory(category === c.code ? "" : c.code)}>
                  <i className="size-2 rounded-full" style={{ background: built?.colors.get(c.code) }} />{c.name}
                </Chip>
              ))}
            </div>
          </div>
          <div className="pointer-events-auto flex items-start gap-2">
            {proposals && proposals.length > 0 && (
              <Button variant="outline" size="sm" onClick={() => setShowProposals(true)}><Lightbulb /> 整理建议 {proposals.length}</Button>
            )}
            <div className="relative w-56">
              <Search className="pointer-events-none absolute left-2.5 top-1/2 size-4 -translate-y-1/2 text-faint" />
              <Input value={find} onChange={(e) => setFind(e.target.value)} placeholder="找主题" className="h-8 bg-panel/90 pl-8 text-[14px]" />
              {matches.length > 0 && (
                <ul className="absolute right-0 top-9 z-10 w-full overflow-hidden rounded-xl border border-line bg-panel shadow-lg">
                  {matches.map((t) => (
                    <li key={t.id}>
                      <button type="button" onClick={() => { select(String(t.id)); flyTo(String(t.id)); setFind(""); }}
                        className="block w-full truncate px-3 py-2 text-left text-[13.5px] hover:bg-black/[0.04]">{t.name}<span className="ml-1 text-faint">· {t.item_count}</span></button>
                    </li>
                  ))}
                </ul>
              )}
            </div>
          </div>
        </div>
        {!data && <div className="absolute inset-0 grid place-items-center text-[14px] text-muted">正在排布主题…</div>}
      </div>

      {selected && wide && (
        <aside className="scroll-quiet w-[440px] shrink-0 overflow-y-auto border-l border-line bg-panel p-6">
          <div className="mb-3 flex justify-end">
            <button type="button" aria-label="关闭" onClick={() => select(null)} className="grid size-8 place-items-center rounded-full text-muted hover:bg-sidebar hover:text-ink"><X className="size-4" /></button>
          </div>
          <TopicContent id={Number(selected)} compact />
        </aside>
      )}
      {!wide && (
        <Sheet open={!!selected} onOpenChange={(o) => !o && select(null)} title="主题">
          <div className="scroll-quiet flex-1 overflow-y-auto px-5 pb-8 pt-14">{selected && <TopicContent id={Number(selected)} compact />}</div>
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

function Chip({ active, onClick, children }: { active: boolean; onClick: () => void; children: React.ReactNode }) {
  return (
    <button type="button" onClick={onClick} aria-pressed={active}
      className={cn("inline-flex h-7 items-center gap-1.5 rounded-full border border-line bg-panel/90 px-3 text-[13px] text-muted backdrop-blur hover:text-ink",
        active && "border-ink bg-ink text-white hover:text-white")}>
      {children}
    </button>
  );
}
