import type { TopicGraph } from "@/lib/api";

/** The knowledge graph's data and look, without the 3D engine: the graph page builds its lists and panel
 *  from this at once, while lib/graph3d (three.js, about 1.5 MB) loads in the background. */

/** How the stage looks: its colours and proportions in one place. */
export const STAGE = {
  background: "linear-gradient(180deg, #FFFFFF 0%, #F7F7F5 45%, #EEEEEA 100%)",  // CSS, behind the canvas
  fog: "#F3F3F0",    // what far topics fade into
  fogReach: 2200,    // how far behind the point looked at things fade out completely
  // The app's own tones (its accent indigo first), not candy colours: the stage sits beside the reading panel.
  categories: { ai: "#4B57D6", growth: "#1B8F7A", life: "#D0872A", edu: "#9A55C9" } as Record<string, string>,
  spare: ["#C2457A", "#2F7FB8", "#8C7A1F", "#5B6B7F"],
  core: 0.4,         // the core's size against the shell
  glow: 0.85,        // how much a core shines by itself; more when its topic is in focus
  focusGlow: 1.3,
  lattice: 7.4,      // topics at least this large also get a woven wire shell
  dim: 0.08,         // opacity of topics outside the focus
  floor: { lines: ["#A9AFD8", "#C2C6E2"], cell: 100, poolOpacity: 0.26 },
  line: "88,96,150", lineAlpha: [0.14, 0.36] as [number, number],  // resting lines: rgb, then alpha = base + strength * range
  focusLine: "75,87,214", focusAlpha: [0.55, 0.45] as [number, number],
  accent: "#4B57D6", // the pulses of light on the lines, the ring round the selected topic
  flow: 8,           // lines at least this strong carry a slow pulse of light at rest
};
const EDGES_PER_TOPIC = 3;   // lines drawn for every topic; the rest appear when a topic is in focus
const ALWAYS_LABELLED = 30;  // the largest topics keep their name on screen (and get an orbit)

export type TopicNode = {
  id: string; name: string; description: string; category: string; items: number; color: string; radius: number; important: boolean;
  x?: number; y?: number; z?: number; vx?: number; vy?: number; vz?: number;
};
export type TopicLink = { source: string | TopicNode; target: string | TopicNode; weight: number; backbone: boolean };
export type Relation = { id: string; name: string; color: string; weight: number };
export type GraphModel = {
  nodes: TopicNode[]; links: TopicLink[]; colors: Map<string, string>;
  categories: { code: string; name: string }[];
  relations: Map<string, Relation[]>;  // per topic, strongest first
};

export const endId = (end: string | TopicNode) => (typeof end === "string" ? end : end.id);

/** Topics, the links worth showing, and each topic's relations. Pure: the page uses it for its lists too. */
export function buildModel(data: TopicGraph): GraphModel {
  const colors = new Map(data.categories.map((c, i) => [c.code, STAGE.categories[c.code] || STAGE.spare[i % STAGE.spare.length]]));
  const nodes: TopicNode[] = data.categories.flatMap((cat) => cat.topics.map((t) => ({
    id: String(t.id), name: t.name, description: t.description || "", category: cat.code, items: t.item_count,
    color: colors.get(cat.code)!, radius: 3.5 + Math.sqrt(t.item_count) * 2, important: false,
  })));
  [...nodes].sort((a, b) => b.items - a.items).slice(0, ALWAYS_LABELLED).forEach((n) => { n.important = true; });
  const byId = new Map(nodes.map((n) => [n.id, n]));

  // Every topic's strongest connections form the backbone (drawing all of them is a hairball).
  // A topic with no strong connection keeps its single best one, so nothing floats alone without reason.
  const perNode = new Map<string, { other: string; weight: number }[]>();
  for (const l of data.links) {
    const a = String(l.a), b = String(l.b);
    if (!byId.has(a) || !byId.has(b)) continue;
    perNode.set(a, [...(perNode.get(a) || []), { other: b, weight: l.weight }]);
    perNode.set(b, [...(perNode.get(b) || []), { other: a, weight: l.weight }]);
  }
  const key = (a: string, b: string) => (a < b ? `${a}|${b}` : `${b}|${a}`);
  const backbone = new Set<string>();
  for (const [id, list] of perNode) {
    list.sort((x, y) => y.weight - x.weight);
    const strong = list.filter((l) => l.weight >= 2).slice(0, EDGES_PER_TOPIC);
    for (const l of strong.length ? strong : list.slice(0, 1)) backbone.add(key(id, l.other));
  }
  const links: TopicLink[] = [];
  const relations = new Map<string, Relation[]>(nodes.map((n) => [n.id, []]));
  for (const l of data.links) {
    const a = String(l.a), b = String(l.b);
    if (!byId.has(a) || !byId.has(b)) continue;
    const inBackbone = backbone.has(key(a, b));
    if (l.weight < 2 && !inBackbone) continue;
    links.push({ source: a, target: b, weight: l.weight, backbone: inBackbone });
    relations.get(a)!.push({ id: b, name: byId.get(b)!.name, color: byId.get(b)!.color, weight: l.weight });
    relations.get(b)!.push({ id: a, name: byId.get(a)!.name, color: byId.get(a)!.color, weight: l.weight });
  }
  for (const list of relations.values()) list.sort((x, y) => y.weight - x.weight);
  return { nodes, links, colors, relations, categories: data.categories.filter((c) => c.topics.length).map((c) => ({ code: c.code, name: c.name })) };
}
