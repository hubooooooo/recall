import ForceGraph3D from "3d-force-graph";
import {
  AmbientLight, BufferGeometry, CanvasTexture, Color, DirectionalLight, EdgesGeometry, Float32BufferAttribute, Fog, GridHelper, Group,
  IcosahedronGeometry, LineBasicMaterial, LineLoop, LineSegments, Mesh, MeshBasicMaterial, MeshPhysicalMaterial, PlaneGeometry,
  ShaderMaterial, SphereGeometry, Sprite, SpriteMaterial, UniformsLib, UniformsUtils, Vector3,
  type Object3D, type PerspectiveCamera,
} from "three";
import type { OrbitControls } from "three/addons/controls/OrbitControls.js";
import { CSS2DObject, CSS2DRenderer } from "three/addons/renderers/CSS2DRenderer.js";
import type { TopicGraph } from "@/lib/api";

/** The knowledge graph in 3D. Topics are glass orbs with a bright core (the larger ones also get a woven
 *  shell, the largest an orbit with a satellite), grouped by category; lines are how strongly two topics are
 *  connected. They float over a pale grid floor that fades into the distance. Text is DOM laid over the
 *  canvas, so names stay sharp at any zoom. */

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
const NEAR = 360;            // other names appear when the camera is this close

export type TopicNode = {
  id: string; name: string; description: string; category: string; items: number; color: string; radius: number; important: boolean;
  x?: number; y?: number; z?: number; vx?: number; vy?: number; vz?: number;
};
type TopicLink = { source: string | TopicNode; target: string | TopicNode; weight: number; backbone: boolean };
export type Relation = { id: string; name: string; color: string; weight: number };
export type GraphModel = {
  nodes: TopicNode[]; links: TopicLink[]; colors: Map<string, string>;
  categories: { code: string; name: string }[];
  relations: Map<string, Relation[]>;  // per topic, strongest first
};

const endId = (end: string | TopicNode) => (typeof end === "string" ? end : end.id);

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

// ---------------------------------------------------------------- small drawing helpers

function seeded(seed: number) {
  let a = seed >>> 0;
  return () => { a = (a + 0x6d2b79f5) >>> 0; let t = Math.imul(a ^ (a >>> 15), a | 1); t ^= t + Math.imul(t ^ (t >>> 7), t | 61); return ((t ^ (t >>> 14)) >>> 0) / 4294967296; };
}

function canvasTexture(draw: (ctx: CanvasRenderingContext2D, size: number) => void) {
  const size = 128;
  const canvas = document.createElement("canvas");
  canvas.width = canvas.height = size;
  draw(canvas.getContext("2d")!, size);
  return new CanvasTexture(canvas);
}

/** A round fade-out: the given [position along the radius, alpha] stops, then nothing at the edge. */
const fadeTexture = (stops: [number, number][]) => canvasTexture((ctx, s) => {
  const g = ctx.createRadialGradient(s / 2, s / 2, 0, s / 2, s / 2, s / 2);
  for (const [at, alpha] of stops) g.addColorStop(at, `rgba(255,255,255,${alpha})`);
  g.addColorStop(1, "rgba(255,255,255,0)");
  ctx.fillStyle = g; ctx.fillRect(0, 0, s, s);
});
const bloomTexture = () => fadeTexture([[0, 0.9], [0.22, 0.35], [0.5, 0.1]]);  // the light round a core: bright, gone quickly
const poolTexture = () => fadeTexture([[0, 0.6], [0.45, 0.4], [0.75, 0.12]]);  // a topic's colour on the floor: flat and wide

const ringTexture = () => canvasTexture((ctx, s) => {
  ctx.strokeStyle = "rgba(255,255,255,0.95)"; ctx.lineWidth = 3;
  ctx.beginPath(); ctx.arc(s / 2, s / 2, s / 2 - 6, 0, Math.PI * 2); ctx.stroke();
});

function circlePoints(segments = 72) {
  const positions: number[] = [];
  for (let i = 0; i < segments; i++) positions.push(Math.cos((i / segments) * Math.PI * 2), Math.sin((i / segments) * Math.PI * 2), 0);
  const geometry = new BufferGeometry();
  geometry.setAttribute("position", new Float32BufferAttribute(positions, 3));
  return geometry;
}

/** Pulls each topic towards its category's corner of space, so categories read as clusters. */
function clusterForce(centers: Map<string, [number, number, number]>, strength = 0.15) {
  let nodes: TopicNode[] = [];
  const force = (alpha: number) => {
    for (const n of nodes) {
      const c = centers.get(n.category);
      if (!c) continue;
      n.vx = (n.vx || 0) + (c[0] - (n.x || 0)) * strength * alpha;
      n.vy = (n.vy || 0) + (c[1] - (n.y || 0)) * strength * alpha;
      n.vz = (n.vz || 0) + (c[2] - (n.z || 0)) * strength * alpha;
    }
  };
  force.initialize = (ns: TopicNode[]) => { nodes = ns; };
  return force;
}

// Corners of a tetrahedron first, stretched like a screen (wider than tall, shallow in depth): four categories
// then land in the four quarters of the view from the front and from the side. Then spares.
const CORNERS: [number, number, number][] = [[1.35, 0.95, 0.7], [-1.35, 0.95, -0.7], [1.35, -0.95, -0.7], [-1.35, -0.95, 0.7],
  [0, 1.4, 0], [0, -1.4, 0], [0, 0, 1.5], [0, 0, -1.5]];

// The glass shell of a topic. Clear in the middle, tinted towards the edge, closed by a thin dark rim; lit from
// the upper left of the screen (a sharp highlight and a broad sheen), with the light the glass gathers showing
// on the opposite side. Everything is computed from the surface normal in view space, so the shell looks the
// same from every side, as a sphere should.
const SHELL_VERTEX = `
varying vec3 vNormal;
varying vec3 vView;
#include <fog_pars_vertex>
void main() {
  vec4 mvPosition = modelViewMatrix * vec4(position, 1.0);
  vNormal = normalize(normalMatrix * normal);
  vView = normalize(-mvPosition.xyz);
  gl_Position = projectionMatrix * mvPosition;
  #include <fog_vertex>
}`;
const SHELL_FRAGMENT = `
uniform vec3 uColor;
uniform vec3 uHot;
uniform vec3 uDeep;
varying vec3 vNormal;
varying vec3 vView;
#include <fog_pars_fragment>
void main() {
  vec3 n = normalize(vNormal);
  float facing = clamp(dot(n, normalize(vView)), 0.0, 1.0);
  float rho = sqrt(1.0 - facing * facing);
  vec3 color = mix(uHot, uColor, smoothstep(0.1, 0.95, rho));
  float alpha = 0.2 + 0.3 * pow(rho, 2.6);
  float rim = smoothstep(0.87, 0.975, rho);
  color = mix(color, uDeep, rim);
  alpha = mix(alpha, 0.9, rim);
  vec3 light = normalize(vec3(-0.55, 0.62, 0.56));
  float spark = pow(max(dot(n, light), 0.0), 46.0);
  float sheen = pow(max(dot(n, light), 0.0), 5.0) * 0.14;
  float gathered = pow(max(dot(n.xy, normalize(vec2(0.6, -0.66))), 0.0), 2.0) * smoothstep(0.4, 0.88, rho) * (1.0 - rim) * 0.55;
  color = mix(color, uHot, gathered);
  color = mix(color, vec3(1.0), clamp(spark + sheen, 0.0, 1.0));
  alpha = clamp(alpha + spark * 0.9 + sheen + gathered * 0.3, 0.0, 1.0);
  gl_FragColor = vec4(color, alpha);
  #include <colorspace_fragment>
  #include <fog_fragment>
}`;

const shellMaterial = (color: string) => new ShaderMaterial({
  uniforms: UniformsUtils.merge([UniformsLib.fog, {
    uColor: { value: new Color(color) }, uHot: { value: new Color(color).lerp(new Color("#ffffff"), 0.78) },
    uDeep: { value: new Color(color).multiplyScalar(0.72) },
  }]),
  vertexShader: SHELL_VERTEX, fragmentShader: SHELL_FRAGMENT, transparent: true, depthWrite: false, fog: true,
});

// ---------------------------------------------------------------- the scene

export type TopicScene = {
  setSelected(id: string | null): void;
  setCategory(code: string): void;
  resetView(): void;
  destroy(): void;
};

export function createTopicScene(container: HTMLElement, model: GraphModel, onSelect: (id: string | null) => void): TopicScene {
  const calm = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  const state = { hovered: null as string | null, selected: null as string | null, category: "" };
  // The library moves and annotates the objects it is given: work on copies.
  const nodes = model.nodes.map((n) => ({ ...n }));
  const links = model.links.map((l) => ({ ...l }));
  const byId = new Map(nodes.map((n) => [n.id, n]));
  const weights = new Map<string, Map<string, number>>(nodes.map((n) => [n.id, new Map()]));
  for (const [id, list] of model.relations) for (const r of list) weights.get(id)?.set(r.id, r.weight);
  // The selected topic holds the focus; with nothing selected, pointing at a topic previews its connections.
  const focusId = () => (state.selected && byId.has(state.selected) ? state.selected : state.hovered);
  const touches = (l: TopicLink, id: string | null) => !!id && (endId(l.source) === id || endId(l.target) === id);
  const inCategory = (n: TopicNode) => !state.category || n.category === state.category;

  const labels = new CSS2DRenderer();
  const graph = new ForceGraph3D(container, { controlType: "orbit", extraRenderers: [labels as never] });
  const controls = graph.controls() as OrbitControls;
  const camera = graph.camera() as PerspectiveCamera;

  // ---- topics. Cores are lit from the upper left with a rim light, so they read as round, not as discs.
  const key = new DirectionalLight("#ffffff", 2.4);
  key.position.set(-0.7, 1, 0.8);
  const rim = new DirectionalLight("#ffffff", 0.8);
  rim.position.set(0.9, -0.5, -1);
  graph.lights([new AmbientLight("#ffffff", 1.7), key, rim]);
  const unit = new SphereGeometry(1, 28, 20);
  const flat = new PlaneGeometry(1, 1);
  const weave = new EdgesGeometry(new IcosahedronGeometry(1, 1));
  const circle = circlePoints();
  const bloomMap = bloomTexture();
  const poolMap = poolTexture();
  const ringMap = ringTexture();
  const hitMaterial = new MeshBasicMaterial({ transparent: true, opacity: 0, depthWrite: false });
  const spinning: { object: Object3D; axis: "y" | "z"; speed: number }[] = [];
  const owned: { dispose(): void }[] = [];  // materials made per topic, released with the scene
  const track = <T extends { dispose(): void }>(thing: T) => { owned.push(thing); return thing; };
  type Parts = {
    body: MeshPhysicalMaterial;                                      // the core
    extras: Object3D[];                                              // bloom, shell, lattice, orbit: shown only while the topic is lit
    pool: Mesh<PlaneGeometry, MeshBasicMaterial>; poolOpacity: number;  // its colour on the floor, and that pool's resting opacity
    label: CSS2DObject; el: HTMLElement; weight: HTMLElement;
    width: number; shown: boolean; opacity: number; stamp: number;
  };
  const parts = new Map<string, Parts>();

  const makeTopic = (n: TopicNode) => {
    // The core glows from its middle: nearly white where it faces the eye, its own colour at the edge.
    const body = track(new MeshPhysicalMaterial({
      color: n.color, emissive: n.color, emissiveIntensity: STAGE.glow, roughness: 0.28, metalness: 0.05,
      clearcoat: 1, clearcoatRoughness: 0.18, transparent: true,
    }));
    body.onBeforeCompile = (shader) => {
      shader.uniforms.uHot = { value: new Color(n.color).lerp(new Color("#ffffff"), 0.82) };
      shader.fragmentShader = shader.fragmentShader
        .replace("void main() {", "uniform vec3 uHot;\nvoid main() {")
        .replace("#include <opaque_fragment>", "float coreHeat = pow(saturate(dot(normalize(vViewPosition), normal)), 2.4);\n"
          + "outgoingLight = mix(outgoingLight, uHot, coreHeat * 0.78);\n#include <opaque_fragment>");
    };
    const core = new Mesh(unit, body);
    core.scale.setScalar(n.radius * STAGE.core);

    // A soft bloom of the core's colour inside the glass, so the core has no hard edge (a hard-edged dot in a
    // circle reads as an eye; a light that fades out reads as energy).
    const bloom = new Sprite(track(new SpriteMaterial({ map: bloomMap, color: n.color, transparent: true, opacity: 0.72, depthWrite: false })));
    bloom.scale.setScalar(n.radius * 1.9);
    const shell = new Mesh(unit, track(shellMaterial(n.color)));
    shell.scale.setScalar(n.radius);
    shell.renderOrder = 2;
    const extras: Object3D[] = [bloom, shell];
    const random = seeded(Number(n.id) * 7919 + 13);
    const deep = new Color(n.color).multiplyScalar(0.8);
    if (n.radius >= STAGE.lattice) {
      // A woven shell: the larger topics read as built things, and the lines echo the floor's grid.
      const lattice = new LineSegments(weave, track(new LineBasicMaterial({ color: deep, transparent: true, opacity: 0.34, depthWrite: false })));
      lattice.scale.setScalar(n.radius * 0.97);
      lattice.rotation.set(random() * Math.PI, random() * Math.PI, 0);
      lattice.renderOrder = 1;
      extras.push(lattice);
      spinning.push({ object: lattice, axis: "y", speed: 0.0016 + random() * 0.0012 });
    }
    if (n.important) {
      // An orbit with one satellite: marks the largest topics, and its motion says the graph is alive.
      const orbit = new Group();
      orbit.rotation.set(Math.PI * (0.32 + random() * 0.14), random() * Math.PI, 0);
      const turn = new Group();
      const path = new LineLoop(circle, track(new LineBasicMaterial({ color: deep, transparent: true, opacity: 0.5, depthWrite: false })));
      path.scale.setScalar(n.radius * 1.5);
      const satellite = new Mesh(unit, track(new MeshBasicMaterial({ color: deep })));
      satellite.scale.setScalar(Math.max(0.9, n.radius * 0.085));
      satellite.position.x = n.radius * 1.5;
      turn.add(path, satellite);
      turn.rotation.z = random() * Math.PI * 2;
      orbit.add(turn);
      extras.push(orbit);
      spinning.push({ object: turn, axis: "z", speed: 0.004 + random() * 0.004 });
    }
    // The topic's colour on the floor; placed there once the layout has settled (see onEngineStop).
    const pool = new Mesh(flat, track(new MeshBasicMaterial({ map: poolMap, color: n.color, transparent: true, opacity: 0, depthWrite: false })));
    pool.rotation.x = -Math.PI / 2;
    pool.renderOrder = -1;
    const hit = new Mesh(unit, hitMaterial);  // small topics stay easy to point at; nothing else answers the pointer
    hit.scale.setScalar(Math.max(n.radius * 1.5, 9));
    for (const part of [pool, ...extras]) part.traverse((o) => { o.raycast = () => {}; });

    const el = document.createElement("div");
    el.className = n.important ? "graph3d-label is-major is-hidden" : "graph3d-label is-hidden";
    const name = document.createElement("span");
    name.textContent = n.name;
    const weight = document.createElement("span");
    weight.className = "graph3d-weight";
    el.append(name, weight);
    const label = new CSS2DObject(el);
    label.position.set(0, -n.radius, 0);
    label.center.set(0.5, 0);
    label.visible = false;

    const group = new Group();
    group.add(pool, core, hit, label, ...extras);
    // Width on screen, estimated: CJK characters are a full em wide, the rest about half.
    const em = n.important ? 13 : 12;
    const width = [...n.name].reduce((sum, ch) => sum + (ch.charCodeAt(0) > 0x2e7f ? em : em * 0.56), 14);
    parts.set(n.id, { body, extras, pool, poolOpacity: 0, label, el, weight, width: Math.min(width, em * 15), shown: false, opacity: 1, stamp: 0 });
    return group;
  };

  const tooltip = (n: TopicNode) => {
    const box = document.createElement("div");
    box.className = "graph3d-tip";
    const title = document.createElement("strong");
    title.textContent = n.name;
    const related = model.relations.get(n.id) || [];
    const meta = document.createElement("div");
    meta.className = "meta";
    meta.textContent = `${n.items} 条收藏 · ${related.length} 个关联主题`;
    box.append(title, meta);
    if (n.description) {
      const text = document.createElement("p");
      text.textContent = n.description;
      box.append(text);
    }
    if (related.length) {
      const top = document.createElement("div");
      top.className = "meta";
      top.textContent = `关联最多：${related.slice(0, 3).map((r) => `${r.name}（${r.weight}）`).join("、")}`;
      box.append(top);
    }
    return box;
  };

  // ---- category names, placed above each cluster once the layout has settled
  const categoryLabels = new Map<string, CSS2DObject>();
  for (const c of model.categories) {
    const el = document.createElement("div");
    el.className = "graph3d-category is-off";
    el.textContent = c.name;
    el.style.color = model.colors.get(c.code) || STAGE.accent;
    const label = new CSS2DObject(el);
    label.visible = false;
    categoryLabels.set(c.code, label);
    graph.scene().add(label);
  }

  const selection = new Sprite(new SpriteMaterial({ map: ringMap, color: STAGE.accent, transparent: true, opacity: 0.9, depthTest: false, depthWrite: false }));
  selection.visible = false;
  selection.raycast = () => {};
  // The floor: a grid that runs to the horizon and fades with the fog. It gives the eye a ground and a distance.
  const grid = new GridHelper(8000, 8000 / STAGE.floor.cell, STAGE.floor.lines[0], STAGE.floor.lines[1]);
  grid.material.transparent = true;
  grid.material.depthWrite = false;
  grid.renderOrder = -2;
  grid.visible = false;
  graph.scene().add(selection, grid);
  // Depth cue: what is behind the point being looked at fades towards the background. The range follows the
  // camera (see frame), so the front of the graph stays clear at any zoom.
  const fog = new Fog(STAGE.fog, 1, 4000);
  graph.scene().fog = fog;

  // ---- lines
  const linkVisible = (l: TopicLink) => {
    const a = byId.get(endId(l.source)), b = byId.get(endId(l.target));
    if (!a || !b || !inCategory(a) || !inCategory(b)) return false;
    const focus = focusId();
    return focus ? touches(l, focus) : l.backbone;
  };
  const linkColor = (l: TopicLink) => {
    const strength = Math.min(1, Math.log2(l.weight + 1) / 6);
    const focused = touches(l, focusId());
    const [base, range] = focused ? STAGE.focusAlpha : STAGE.lineAlpha;
    return `rgba(${focused ? STAGE.focusLine : STAGE.line},${(base + strength * range).toFixed(2)})`;
  };
  const linkWidth = (l: TopicLink) => (touches(l, focusId()) ? 0.5 + Math.log2(l.weight + 1) * 0.3 : l.weight >= 12 ? 0.45 : 0);
  // Pulses of light: several, quick, on the lines of the topic in focus; otherwise one, slow, on the strongest lines.
  const linkParticles = (l: TopicLink) => {
    if (calm) return 0;
    const focus = focusId();
    if (focus) return touches(l, focus) ? Math.min(4, 1 + Math.floor(Math.log2(l.weight + 1) / 2)) : 0;
    return l.backbone && l.weight >= STAGE.flow ? 1 : 0;
  };

  graph
    .backgroundColor("rgba(0,0,0,0)")
    .showNavInfo(false)
    .enableNodeDrag(false)
    .showPointerCursor((o) => !!o && "radius" in o)
    .nodeThreeObject((n) => makeTopic(n as TopicNode))
    .nodeLabel((n) => tooltip(n as TopicNode))
    .linkVisibility((l) => linkVisible(l as TopicLink))
    .linkColor((l) => linkColor(l as TopicLink))
    .linkWidth((l) => linkWidth(l as TopicLink))
    .linkOpacity(1)
    .linkDirectionalParticles((l) => linkParticles(l as TopicLink))
    .linkDirectionalParticleSpeed((l) => (touches(l as TopicLink, focusId()) ? 0.006 : 0.0026))
    .linkDirectionalParticleWidth((l) => (touches(l as TopicLink, focusId()) ? 1.7 : 1.3))
    .linkDirectionalParticleColor(() => STAGE.accent)
    .onNodeHover((n) => { state.hovered = n ? (n as TopicNode).id : null; rest(); restyle(); })
    .onNodeClick((n) => onSelect((n as TopicNode).id))
    // A click that misses every topic may still be on a name (names sit where lines converge, so a line
    // is often under the pointer); otherwise it clears the selection.
    .onBackgroundClick((event) => onSelect(labelAt(event.clientX, event.clientY)))
    .onLinkClick((_, event) => onSelect(labelAt(event.clientX, event.clientY)))
    .warmupTicks(260)
    .cooldownTicks(0);

  // ---- layout: categories as clusters, strong connections pull topics together
  const centers = new Map(model.categories.map((c, i) => {
    const corner = CORNERS[i % CORNERS.length];
    return [c.code, [corner[0] * 130, corner[1] * 130, corner[2] * 130] as [number, number, number]];
  }));
  type LinkForce = { distance(fn: (l: TopicLink) => number): LinkForce; strength(fn: (l: TopicLink) => number): LinkForce };
  type ChargeForce = { strength(fn: (n: TopicNode) => number): ChargeForce; distanceMax(d: number): ChargeForce };
  // Tuned against the real graph (about 200 topics): no topics overlap and the whole graph stays within ~340 units.
  (graph.d3Force("link") as unknown as LinkForce)
    .distance((l) => 32 + 56 / Math.sqrt(l.weight))
    .strength((l) => (l.backbone ? Math.min(0.9, 0.16 + Math.log2(l.weight + 1) * 0.09) : 0));
  (graph.d3Force("charge") as unknown as ChargeForce).strength((n) => -26 - n.radius * 5.5).distanceMax(360);
  graph.d3Force("cluster", clusterForce(centers) as never);

  // ---- look and focus
  const ranked = [...nodes].sort((a, b) => b.items - a.items);
  let focusOrder: TopicNode[] = [];  // the focused topic, then what it connects to, strongest first
  const quietCategories = new Set<string>();     // category names switched off by the focus or the filter
  const categoryOn = new Map<string, boolean>();  // what the last frame decided for each name
  function paintTopics() {
    const focus = focusId();
    const near = focus ? weights.get(focus)! : null;
    for (const n of nodes) {
      const p = parts.get(n.id);
      if (!p) continue;
      const lit = inCategory(n) && (!focus || n.id === focus || near!.has(n.id));
      p.body.opacity = lit ? 1 : STAGE.dim;
      p.body.depthWrite = lit;
      p.body.emissiveIntensity = n.id === focus ? STAGE.focusGlow : STAGE.glow;
      for (const extra of p.extras) extra.visible = lit;
      p.pool.visible = lit;
      p.pool.material.opacity = n.id === focus ? Math.min(1, p.poolOpacity * 1.6) : p.poolOpacity;
      p.el.classList.toggle("is-focus", n.id === focus);
      p.weight.textContent = near?.has(n.id) ? String(near.get(n.id)) : "";
    }
    focusOrder = focus ? [byId.get(focus)!, ...[...near!.entries()].sort((a, b) => b[1] - a[1]).map(([id]) => byId.get(id)!)].filter(Boolean) : [];
    for (const code of categoryLabels.keys()) {
      if (focus || (state.category && state.category !== code)) quietCategories.add(code); else quietCategories.delete(code);
    }
  }
  function restyle() {
    paintTopics();
    graph.linkVisibility(graph.linkVisibility()).linkColor(graph.linkColor()).linkWidth(graph.linkWidth())
      .linkDirectionalParticles(graph.linkDirectionalParticles()).linkDirectionalParticleWidth(graph.linkDirectionalParticleWidth());
  }

  // Names. In focus: the topic and what it connects to, strongest first. With a category picked: its topics,
  // largest first. Otherwise the large topics and whatever is close. Names never overlap: they are placed in
  // order of importance and the ones that do not fit fade out (a name already on screen keeps its place, so
  // names do not flicker while the graph turns).
  const size = { w: container.clientWidth || 1, h: container.clientHeight || 1 };
  type Box = [number, number, number, number];
  const taken: Box[] = [];
  const free = (b: Box) => !taken.some((t) => b[0] < t[2] + 4 && b[2] > t[0] - 4 && b[1] < t[3] + 2 && b[3] > t[1] - 2);
  const point = new Vector3();
  const show = (p: Parts, opacity: number) => {
    if (!p.label.visible) p.label.visible = true;
    if (!p.shown) { p.shown = true; p.el.classList.remove("is-hidden"); }
    if (p.opacity !== opacity) { p.opacity = opacity; p.el.style.setProperty("--o", String(opacity)); }
  };
  const hide = (p: Parts, fade: boolean) => {
    if (p.label.visible !== fade) p.label.visible = fade;
    if (p.shown) { p.shown = false; p.el.classList.add("is-hidden"); }
  };
  let tick = 0;
  let frameId = 0;
  const frame = () => {
    frameId = requestAnimationFrame(frame);
    tick++;
    if (!calm) for (const turn of spinning) turn.object.rotation[turn.axis] += turn.speed;
    const away = camera.position.distanceTo(controls.target);
    fog.near = Math.max(1, away - 380);
    fog.far = away + STAGE.fogReach;
    const focus = focusId();
    const pxPerUnit = size.h / (2 * Math.tan((camera.fov * Math.PI) / 360));
    taken.length = 0;
    const place = (n: TopicNode, p: Parts) => {
      p.stamp = tick;
      if (!inCategory(n) || n.x === undefined) return hide(p, false);
      const distance = camera.position.distanceTo(point.set(n.x, n.y || 0, n.z || 0));
      if (!focus && !state.category && !n.important && distance > NEAR) return hide(p, false);
      point.project(camera);
      if (point.z > 1 || Math.abs(point.x) > 1.1 || Math.abs(point.y) > 1.1) return hide(p, false);
      const x = (point.x * 0.5 + 0.5) * size.w, y = (-point.y * 0.5 + 0.5) * size.h + (n.radius * pxPerUnit) / distance + 4;
      const width = n.id === focus ? p.width * 1.15 + 10 : p.width + (focus ? 24 : 0);
      const box: Box = [x - width / 2, y, x + width / 2, y + 19];
      if (n.id !== focus && !free(box)) return hide(p, true);
      taken.push(box);
      show(p, focus || distance < 560 ? 1 : distance < 900 ? 0.78 : 0.6);
    };
    const candidates = focus ? focusOrder : ranked;
    const first = focus ? parts.get(focus) : null;
    if (first) place(byId.get(focus!)!, first);
    for (const kept of [true, false]) {
      for (const n of candidates) {
        const p = parts.get(n.id);
        if (p && p.stamp !== tick && p.shown === kept) place(n, p);
      }
    }
    for (const p of parts.values()) if (p.stamp !== tick) hide(p, false);
    // Category names come last: a topic's name matters more than the heading above its cluster.
    for (const [code, label] of categoryLabels) {
      let on = label.visible && !quietCategories.has(code);
      if (on) {
        point.copy(label.position).project(camera);
        const x = (point.x * 0.5 + 0.5) * size.w, y = (-point.y * 0.5 + 0.5) * size.h, half = (label.element.textContent || "").length * 8.6 + 4;
        const box: Box = [x - half, y - 12, x + half, y + 12];
        on = point.z <= 1 && free(box);
        if (on) taken.push(box);
      }
      if (categoryOn.get(code) !== on) { categoryOn.set(code, on); label.element.classList.toggle("is-off", !on); }
    }

    const chosen = state.selected ? byId.get(state.selected) : null;
    selection.visible = !!chosen && chosen.x !== undefined;
    if (chosen && chosen.x !== undefined) {
      selection.position.set(chosen.x, chosen.y || 0, chosen.z || 0);
      selection.scale.setScalar(chosen.radius * 3.3);
    }
  };

  const labelAt = (x: number, y: number) => {
    for (const [id, p] of parts) {
      if (!p.shown) continue;
      const box = p.el.getBoundingClientRect();
      if (x >= box.left && x <= box.right && y >= box.top && y <= box.bottom) return id;
    }
    return null;
  };

  // ---- camera
  controls.enableDamping = true;
  controls.dampingFactor = 0.12;
  controls.minDistance = 50;
  controls.maxDistance = 1900;
  controls.minPolarAngle = Math.PI * 0.12;  // names hang below their topics: keep "down" pointing down
  controls.maxPolarAngle = Math.PI * 0.56;  // stay above the floor
  controls.autoRotateSpeed = 0.4;
  let idle: ReturnType<typeof setTimeout> | undefined;
  const drift = () => { controls.autoRotate = !calm && !state.selected && !state.hovered; };
  function rest() {  // stop turning while the owner is doing something; resume after a quiet while
    controls.autoRotate = false;
    clearTimeout(idle);
    idle = setTimeout(drift, 12_000);
  }
  controls.addEventListener("start", rest);

  /** Bring a topic and the topics it connects to into view, keeping the current viewing direction. */
  function flyTo(n: TopicNode, ms = 900) {
    if (n.x === undefined) return;
    let reach = 0;
    for (const id of weights.get(n.id)!.keys()) {
      const other = byId.get(id);
      if (other?.x !== undefined) reach = Math.max(reach, Math.hypot(other.x - n.x, (other.y || 0) - (n.y || 0), (other.z || 0) - (n.z || 0)));
    }
    const distance = Math.min(560, Math.max(170, reach * 1.5 + 70));
    const direction = camera.position.clone().sub(controls.target);
    if (direction.lengthSq() < 1) direction.set(0, 0, 1);
    direction.normalize().multiplyScalar(distance);
    const target = { x: n.x, y: n.y || 0, z: n.z || 0 };
    graph.cameraPosition({ x: target.x + direction.x, y: target.y + direction.y, z: target.z + direction.z }, target, calm ? 0 : ms);
  }

  /** Frame a set of topics from the current viewing direction. (The library's own zoomToFit measures the
   *  objects, which are not placed yet when the layout stops; the layout's coordinates are.) */
  function frameTopics(list: TopicNode[], ms: number) {
    const placed = list.filter((n) => n.x !== undefined);
    if (!placed.length) return;
    const centre = placed.reduce((sum, n) => sum.add(point.set(n.x!, n.y || 0, n.z || 0)), new Vector3()).divideScalar(placed.length);
    const reach = Math.max(...placed.map((n) => Math.hypot(n.x! - centre.x, (n.y || 0) - centre.y, (n.z || 0) - centre.z) + n.radius));
    const half = (camera.fov * Math.PI) / 360;
    const narrow = Math.min(half, Math.atan(Math.tan(half) * camera.aspect));  // portrait screens are limited by width
    // A little inside (the edges are sparse); on a tall screen much more, or everything would be tiny.
    const distance = Math.min(controls.maxDistance, Math.max(160, (reach / Math.sin(narrow)) * (camera.aspect < 1 ? 0.62 : 0.9)));
    const direction = camera.position.clone().sub(controls.target);
    if (direction.lengthSq() < 1) direction.set(0, 0.15, 1);
    direction.normalize().multiplyScalar(distance);
    graph.cameraPosition({ x: centre.x + direction.x, y: centre.y + direction.y, z: centre.z + direction.z },
      { x: centre.x, y: centre.y, z: centre.z }, calm ? 0 : ms);
  }
  const frameAll = (ms: number) => frameTopics(nodes.filter(inCategory), ms);

  let settled = false;
  graph.onEngineStop(() => {
    if (settled) return;  // restyling wakes the engine for one tick: only the first stop is the layout settling
    settled = true;
    // The floor lies a little under the lowest topic; a pool is wider and fainter the higher its topic floats.
    const floorY = Math.min(...nodes.map((n) => (n.y || 0) - n.radius)) - 60;
    grid.position.y = floorY;
    grid.visible = true;
    for (const n of nodes) {
      const p = parts.get(n.id);
      if (!p) continue;
      const height = (n.y || 0) - floorY;
      p.pool.position.y = 0.5 - height;
      p.pool.scale.setScalar(n.radius * (2.4 + height / 420));
      p.poolOpacity = STAGE.floor.poolOpacity * Math.min(1, Math.max(0.35, 1.1 - height / 800));
    }
    paintTopics();  // the topics' objects exist only now: one selected from the address was styled before they did
    for (const [code, label] of categoryLabels) {
      const members = nodes.filter((n) => n.category === code && n.x !== undefined);
      if (!members.length) continue;
      const centre = members.reduce((sum, n) => sum.add(point.set(n.x!, n.y || 0, n.z || 0)), new Vector3()).divideScalar(members.length);
      const top = Math.max(...members.map((n) => (n.y || 0) + n.radius));
      label.position.set(centre.x, top + 26, centre.z);
      label.visible = true;
    }
    const chosen = state.selected ? byId.get(state.selected) : null;
    if (chosen) flyTo(chosen, 0);
    else frameAll(1400);
    drift();
  });

  graph.cameraPosition({ x: 0, y: 760, z: 2300 });  // start far away and above (the floor shows its perspective): the first move is a glide in
  graph.graphData({ nodes, links });
  restyle();
  frame();

  const resize = new ResizeObserver(() => {
    size.w = container.clientWidth || 1;
    size.h = container.clientHeight || 1;
    graph.width(size.w).height(size.h);
  });
  resize.observe(container);

  return {
    setSelected(id) {
      if (state.selected === id) return;
      state.selected = id;
      rest();
      restyle();
      const chosen = id ? byId.get(id) : null;
      if (chosen && settled) flyTo(chosen);
    },
    setCategory(code) {
      if (state.category === code) return;
      state.category = code;
      restyle();
      if (settled && !state.selected) { rest(); frameAll(900); }
    },
    resetView() {
      rest();
      frameAll(900);
    },
    destroy() {
      cancelAnimationFrame(frameId);
      clearTimeout(idle);
      resize.disconnect();
      controls.removeEventListener("start", rest);
      const renderer = graph.renderer();
      graph._destructor();
      for (const thing of [...owned, unit, flat, weave, circle, grid.geometry, grid.material, bloomMap, poolMap, ringMap, hitMaterial, selection.material]) thing.dispose();
      renderer.dispose();
      renderer.forceContextLoss();  // browsers allow only a handful of live WebGL contexts
      container.replaceChildren();
    },
  };
}
