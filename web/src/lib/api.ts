// Talking to Recall's owner-only /api/brain. The session cookie does the authentication.

export class ApiError extends Error {
  status: number;
  code?: string;
  constructor(status: number, detail: unknown) {
    const d = detail as { message?: string; code?: string } | string | undefined;
    super((typeof d === "string" ? d : d?.message) || `请求失败（${status}）`);
    this.status = status;
    this.code = typeof d === "object" ? d?.code : undefined;
  }
  get notPaired() {
    return this.status === 403 || this.status === 503;
  }
}

export async function api<T>(path: string, { method = "GET", body }: { method?: string; body?: unknown } = {}): Promise<T> {
  const res = await fetch(`/api/brain${path}`, {
    method,
    credentials: "same-origin",
    headers: body ? { "Content-Type": "application/json" } : {},
    body: body ? JSON.stringify(body) : undefined,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new ApiError(res.status, data.detail);
  return data.data as T;
}

export function query(params: Record<string, string | number | null | undefined>): string {
  const q = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) if (v !== null && v !== undefined && v !== "") q.set(k, String(v));
  const s = q.toString();
  return s ? `?${s}` : "";
}

// ---------------------------------------------------------------- types

export type TopicRef = { id: number; name: string; category_code?: string };

export type Item = {
  id: number;
  title: string;
  platform: string;
  author: string;
  canonical_url: string;
  cover_url: string;
  collected_at: string | null;
  published_at: string | null;
  duration_s: number | null;
  stage: string;
  depth: string;
  needs_transcript?: number;  // 1: no subtitles, the daily batch left it for a transcription
  error: string;
  origin: string;
  via?: string;  // share / sync: saved now; import: an old favourite
  when?: string | null;  // when the content appeared: published, else saved (trails only)
  outdated_status: string;
  outdated_reason?: string;
  summary_zh?: string;
  topics?: TopicRef[];
  match?: { text: string; kind: string; t_start: number | null; url: string };
};

export type Insight = {
  summary_zh: string;
  points: string[];
  quotes: string[];
  concepts: string[];
  actions: string[];
  timeliness?: string;
  recall_note_zh?: string;
};

export type ItemLink = {
  id: number;
  relation: string;
  strength: number;
  rationale_zh: string;
  src_item_id: number;
  dst_item_id: number;
  other: Item;
  earlier?: boolean;  // the other item appeared before this one
};

export type ItemDetail = {
  item: Item;
  insight: Insight | null;
  actions?: { text: string; status: "" | Action["status"] }[];  // the insight's actions; "": not a to-do yet
  topics: TopicRef[];
  concepts: { id: number; name: string }[];
  links: ItemLink[];
  similar?: SimilarItem[];                 // not deep-read: what it is close to, in place of links
  trails?: { id: number; name: string }[];  // not deep-read: the topics whose trail it hangs on
  transcript: { start: number; end: number; text: string }[];
  body_text: string;
  transcript_source: string;
  superseded_by: { id: number; title: string } | null;
};

export type Citation = {
  n: number;
  item_id: number;
  title: string;
  platform: string;
  author: string;
  kind: string;
  t_start: number | null;
  clock: string;
  url: string;
  quote: string;
};

/** What one answer run tells the page: progress lines, then the answer or an error. */
export type AskEvent =
  | { type: "status"; message: string; titles: string[] }
  | { type: "answer"; answer_zh: string; citations: Citation[]; insufficient: boolean; sources: number }
  | { type: "error"; message: string };

export type Status = {
  depth: { deep: number; coarse: number; to_transcribe?: number; reading: number; failed: number };
  stages: Record<string, number>;
};

export const coverUrl = (item: { id: number; cover_url?: string }) =>
  item.cover_url ? `/api/brain/items/${item.id}/cover` : null;

// ---------------------------------------------------------------- streaming answers

// The AG-UI events (https://docs.ag-ui.com) /api/brain/agui sends for one run; see app/brain/api_chat.py.
type AguiEvent =
  | { type: "ACTIVITY_SNAPSHOT"; activityType: string; content: { message?: string; titles?: string[] } }
  | { type: "TEXT_MESSAGE_CONTENT"; delta: string }
  | { type: "CUSTOM"; name: string; value: { citations?: Citation[]; insufficient?: boolean; sources?: number } }
  | { type: "RUN_ERROR"; message: string }
  | { type: "RUN_FINISHED" }
  | { type: "RUN_STARTED" | "TEXT_MESSAGE_START" | "TEXT_MESSAGE_END" };

/** The JSON payloads of a text/event-stream body, one per "data:" line. */
async function* sseEvents<T>(body: ReadableStream<Uint8Array>): AsyncGenerator<T> {
  const reader = body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  try {
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      let cut: number;
      while ((cut = buffer.indexOf("\n\n")) >= 0) {
        const chunk = buffer.slice(0, cut);
        buffer = buffer.slice(cut + 2);
        for (const line of chunk.split("\n")) {
          if (line.startsWith("data: ")) {
            try {
              yield JSON.parse(line.slice(6)) as T;
            } catch {
              /* a malformed line: skip it */
            }
          }
        }
      }
    }
  } finally {
    reader.cancel().catch(() => {});  // the caller stopped reading: let the connection go
  }
}

const randomId = () => (globalThis.crypto?.randomUUID?.() ?? `${Date.now().toString(36)}${Math.random().toString(36).slice(2, 10)}`);

/**
 * Ask a question in a conversation: one AG-UI run. The server keeps the conversation under
 * threadId and reads a follow-up against the turns it stored, so only the new question is sent.
 * Ends with an "answer" or an "error"; a stream that ends with neither was cut off.
 */
export async function* runChat(
  threadId: string, question: { id?: string; text: string }, itemId: number | null, signal: AbortSignal,
): AsyncGenerator<AskEvent> {
  const res = await fetch("/api/brain/agui", {
    method: "POST",
    credentials: "same-origin",
    headers: { "Content-Type": "application/json", Accept: "text/event-stream" },
    body: JSON.stringify({
      threadId, runId: randomId(), state: {}, tools: [], context: [],
      messages: [{ id: question.id || randomId(), role: "user", content: question.text }],
      forwardedProps: itemId === null ? {} : { item_id: itemId },
    }),
    signal,
  });
  if (!res.ok || !res.body) {
    const data = await res.json().catch(() => ({}));
    throw new ApiError(res.status, data.detail);
  }
  let text = "";
  let answer: { citations?: Citation[]; insufficient?: boolean; sources?: number } = {};
  for await (const event of sseEvents<AguiEvent>(res.body)) {
    if (event.type === "ACTIVITY_SNAPSHOT" && event.activityType === "recall.progress") {
      yield { type: "status", message: event.content.message || "", titles: event.content.titles || [] };
    } else if (event.type === "TEXT_MESSAGE_CONTENT") {
      text += event.delta;
    } else if (event.type === "CUSTOM" && event.name === "recall.answer") {
      answer = event.value;
    } else if (event.type === "RUN_ERROR") {
      yield { type: "error", message: event.message };
      return;
    } else if (event.type === "RUN_FINISHED") {
      yield { type: "answer", answer_zh: text, citations: answer.citations || [], insufficient: !!answer.insufficient, sources: answer.sources || 0 };
      return;
    }
  }
}

// ---------------------------------------------------------------- more types (step two)

export type GraphTopic = { id: number; name: string; description: string; item_count: number; new_7d: number; new_30d: number; hot: boolean; new: boolean };
export type GraphCategory = { code: string; name: string; item_count?: number; topics: GraphTopic[] };
export type TopicGraph = { categories: GraphCategory[]; links: { a: number; b: number; weight: number }[] };

export type PagePoint = { text: string; items?: number[]; when?: string };
export type TopicPageData = {
  one_liner?: string; consensus?: PagePoint[]; disputes?: PagePoint[]; timeline?: PagePoint[];
  my_views?: PagePoint[]; outdated?: PagePoint[];
};
export type TopicDetail = {
  topic: { id: number; name: string; description: string; item_count: number; category_code: string; page_updated_at: string | null };
  page: TopicPageData | null;
  category: { code: string; name: string } | null;
  generating: boolean;
  items: Item[];
  related: { id: number; name: string; shared: number }[];
};

// Trails (app/brain/api_trails.py): items in the order they appeared, and the links between them.
export type TrailLink = { link_id: number; item_id: number; relation: string; strength: number; rationale_zh: string };
/** loose: not deep-read, hung on the trail by similarity alone; near: the trail's deep-read items it is closest to. */
export type TrailItem = Item & { prev: TrailLink[]; outside: number; loose?: boolean; near?: { item_id: number; distance: number }[] };
export type TopicTrail = {
  topic: { id: number; name: string; description: string; item_count: number; category_code: string };
  category: { code: string; name: string } | null;
  items: TrailItem[];
  links: number;
  loose?: number;        // loose items included
  loose_total?: number;  // loose items there are
};
/** For an item that was not deep-read: a deep-read item it sits close to. */
export type SimilarItem = { other: Item; distance: number; earlier: boolean };
export type FeedLink = { link_id: number; item: Item; relation: string; strength: number; rationale_zh: string };
export type FeedItem = Item & {
  read_at: string | null; recall_note_zh: string; prev: FeedLink[]; next: FeedLink[]; prev_count: number; next_count: number;
  trail_topic: { id: number; name: string } | null;
};
export type TrailFeed = { items: FeedItem[]; next_offset: number | null };
export type TopicMap = { categories: GraphCategory[] };

export type Insights = {
  total: number;
  monthly: ({ month: string } & Record<string, number | string>)[];
  categories: { code: string; name: string; items: number; deep: number; topics: number }[];
  relations: Record<string, number>;
  usage: { day: string; realtime: number; backlog: number }[];
  quota: { realtime: number; backlog: number };
  platforms: Record<string, { deep: number; coarse: number; to_transcribe?: number; reading: number; failed: number }>;
  growing: { id: number; name: string; category: string; item_count: number; new_30d: number; new_7d: number }[];
};

export type Proposal = { id: number; kind: "merge" | "rename"; category: string; reason: string;
  payload: { from_name?: string; into_name?: string; old_name?: string; name?: string } };

export type DigestSummary = { id: number; kind: "daily" | "weekly"; title: string; period_key: string; created_at: string };
export type ItemBrief = { id: number; title: string; platform: string; outdated?: boolean };
export type DigestPick = { link_id: number; relation: string; note: string; rationale: string; src: ItemBrief; dst: ItemBrief };
export type Digest = DigestSummary & {
  headline?: string; picks?: DigestPick[]; candidates?: number;
  stats?: { saved: number; read: number; deep_read_imports?: number; links: number; actions?: { done?: number; open?: number };
    hot?: { id: number; name: string; new_7d: number }[] };
  gains?: PagePoint[]; changes?: PagePoint[]; next_week?: string[];
  items?: Record<string, ItemBrief>; proposals?: Proposal[];
};

export type Action = { id: number; text: string; status: "open" | "done" | "dropped"; done_at: string | null;
  item: ItemBrief | null };

export type OutputKind = { code: string; name: string; forms: string[] };
export type OutputOptions = { kinds: OutputKind[]; topics: { id: number; name: string; item_count: number }[];
  periods: { days: number | null; name: string }[] };
export type OutputSummary = { id: number; kind: string; kind_name?: string; form: string; status: "generating" | "draft" | "final" | "failed";
  title: string; request: string; created_at: string; updated_at: string };
export type OutputCitation = { n: number; item_id: number; title: string; platform: string; url: string; outdated: boolean; coarse: boolean };
export type Output = OutputSummary & { kind_name: string; body: string; error: string; citations: OutputCitation[];
  topic: { id: number; name: string } | null; feedback: string[] };

export type Source = {
  id: number; name: string; platform: string; status: string; enabled: boolean; ever_ok: boolean;
  last_ok_at: string | null; next_run_at: string | null; last_error: string; fail_kind: string;
  login_command: string; login_text: string; can_import: boolean; import_status: string; imported: number;
  deep_per_day: number; days_left: number; depth: { deep?: number; coarse?: number; to_transcribe?: number; reading?: number };
  config?: { folders?: Record<string, { title: string; count?: number; enabled?: boolean }> };
  runs: { id: number; ok: boolean; found: number; new: number; finished_at: string | null }[];
  diagnosis: { cause_zh: string; owner_action_zh?: string; options?: { plan_zh: string; pros_zh?: string; cons_zh?: string }[];
    code_changes?: { file: string; change_zh: string }[] } | null;
};
export type Notice = { id: number; title: string; body: string; created_at: string; delivered: number; error: string };
export type PushSettings = { daily: { enabled: boolean; hour: number }; weekly: { enabled: boolean; hour: number; weekday: number };
  actions: { enabled: boolean; hour: number; weekdays: number[] } };
export type Device = { id: number; device_name: string; created_at: string; last_used_at: string | null };
