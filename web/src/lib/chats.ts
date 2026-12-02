import { useSyncExternalStore } from "react";
import { useQuery, type QueryClient } from "@tanstack/react-query";
import type { ChatModelRunResult, ThreadMessageLike } from "@assistant-ui/react";
import { ApiError, api, type Citation } from "@/lib/api";

// Conversations are kept on the Recall server (/api/brain/threads), so the phone and the computer
// show the same ones. The browser only names a new conversation and remembers what it is waiting for.

export type ChatSummary = { id: string; title: string; updatedAt: number; aboutItem: number | null };
export type ChatRecord = ChatSummary & { messages: ThreadMessageLike[] };

type ServerThread = { id: string; title: string; about_item: number | null; updated_at: string };
type ServerMessage = { id: string; role: "user" | "assistant"; kind: "text" | "error" | "stopped"; content: string; citations: Citation[] };
type ServerChat = { thread: ServerThread | null; messages: ServerMessage[] };

// ---------------------------------------------------------------- what a message is drawn from

export type Parts = NonNullable<ChatModelRunResult["content"]>;

// [n] in an answer becomes a link the renderer draws as a citation chip: #cite-<n>-<item id>
function linkCitations(text: string, citations: Citation[]): string {
  const byN = new Map(citations.map((c) => [c.n, c.item_id]));
  return text.replace(/\[(\d+)\](?!\()/g, (m, n) => (byN.has(Number(n)) ? `[${n}](#cite-${n}-${byN.get(Number(n))})` : m));
}

export const statusParts = (message: string, titles: string[] = []): Parts =>
  [{ type: "data", name: "recall-status", data: { message, titles } }];
export const errorParts = (message: string): Parts => [{ type: "data", name: "recall-error", data: { message } }];
export const answerParts = (text: string, citations: Citation[]): Parts => [
  { type: "text", text: linkCitations(text, citations) },
  ...(citations.length ? [{ type: "data" as const, name: "recall-sources", data: { citations } }] : []),
];

function toMessage(m: ServerMessage): ThreadMessageLike {
  if (m.role === "user") return { id: m.id, role: "user", content: [{ type: "text", text: m.content }] };
  // A status left in a finished message is drawn as "已停止" (ChatPage's StatusPart).
  const parts = m.kind === "error" ? errorParts(m.content) : m.kind === "stopped" ? statusParts("已停止") : answerParts(m.content, m.citations);
  return { id: m.id, role: "assistant", content: parts as ThreadMessageLike["content"] };
}

const toSummary = (t: ServerThread): ChatSummary =>
  ({ id: t.id, title: t.title, aboutItem: t.about_item, updatedAt: Date.parse(t.updated_at) || 0 });

// ---------------------------------------------------------------- the server's copy

export const chatsKey = ["threads"] as const;

/** The conversations, latest first. `ready` is false until the first answer from the server. */
export function useChatList(): { chats: ChatSummary[]; ready: boolean } {
  const { data, isPending } = useQuery({
    queryKey: chatsKey,
    queryFn: async () => (await api<{ threads: ServerThread[] }>("/threads")).threads.map(toSummary),
    staleTime: 30_000,
    refetchOnWindowFocus: true,  // a conversation held on the other device shows up when this one comes back
  });
  return { chats: data ?? [], ready: !isPending };
}

/** One conversation with its messages; null when nobody has asked in it yet. */
export async function loadChat(id: string): Promise<ChatRecord | null> {
  const data = await api<ServerChat>(`/threads/${encodeURIComponent(id)}`);
  return data.thread ? { ...toSummary(data.thread), messages: data.messages.map(toMessage) } : null;
}

/** Delete a conversation. Resolves to a function that puts it back ("撤销"). */
export async function removeChat(id: string): Promise<() => Promise<void>> {
  const path = `/threads/${encodeURIComponent(id)}`;
  const { thread, messages } = await api<ServerChat>(path);
  await api(path, { method: "DELETE" });
  return async () => {
    if (!thread) return;
    await api("/threads/import", { method: "POST", body: { threads: [{
      id, title: thread.title, about_item: thread.about_item, updated_at: Date.parse(thread.updated_at) || undefined,
      messages: messages.map(({ id: mid, role, kind, content, citations }) => ({ id: mid, role, kind, content, citations })),
    }] } });
  };
}

// ---------------------------------------------------------------- new conversations

// Ids made on this page and not asked in yet: there is nothing to load for them.
const unused = new Set<string>();
export function newChatId(): string {
  const id = `c${Date.now().toString(36)}${Math.random().toString(36).slice(2, 6)}`;
  unused.add(id);
  return id;
}
export const isUnusedChat = (id: string) => unused.has(id);
export const markChatUsed = (id: string) => { unused.delete(id); };

// ---------------------------------------------------------------- answers still on their way

// A question keeps being answered after its page is left. The server stores the answer; the page
// loads the conversation again when it lands.
const listeners = new Set<() => void>();
let activity = 0;
const pending = new Set<string>();
const finished = new Map<string, number>();
const changed = () => { activity += 1; listeners.forEach((fn) => fn()); };

/** Re-render when an answer that was left behind lands. */
export function useAnswerActivity(): number {
  return useSyncExternalStore((fn) => { listeners.add(fn); return () => listeners.delete(fn); }, () => activity, () => activity);
}
export const isAnswerPending = (id: string) => pending.has(id);
export const finishedRevision = (id: string) => finished.get(id) || 0;
export function markAnswerPending(id: string, on: boolean) {
  if (on) pending.add(id); else pending.delete(id);
  changed();
}
/** The server's copy of this conversation moved on without the page: load it again. */
export function markAnswerFinished(id: string) {
  pending.delete(id);
  finished.set(id, finishedRevision(id) + 1);
  changed();
}

// ---------------------------------------------------------------- conversations from before the server kept them

// Until 2026-12 conversations lived in this browser's localStorage. They are copied to the server
// once (per browser); a conversation the server already has is left as it is. The old copy stays.
const LEGACY_KEY = "recall.chats.v1";
const LEGACY_MOVED = "recall.chats.v1.moved";
type LegacyChat = { id: string; title?: string; updatedAt?: number; aboutItem?: number | null; messages?: ThreadMessageLike[] };
type LegacyPart = { type?: string; text?: string; name?: string; data?: { message?: string; citations?: Citation[] } };

const validId = (id: unknown): id is string => typeof id === "string" && /^[A-Za-z0-9_.:-]{1,64}$/.test(id);

function legacyMessages(messages: ThreadMessageLike[]) {
  const seen = new Set<string>();
  const out: { id: string; role: string; kind: string; content: string; citations: Citation[] }[] = [];
  messages.slice(-400).forEach((m, n) => {
    const parts: LegacyPart[] = typeof m.content === "string" ? [{ type: "text", text: m.content }] : (m.content as LegacyPart[]) || [];
    const text = parts.filter((p) => p.type === "text").map((p) => p.text || "").join("\n").slice(0, 20_000);
    const data = (name: string) => parts.find((p) => p.type === "data" && p.name === name)?.data;
    const id = validId(m.id) && !seen.has(m.id) ? m.id : `l${n}`;
    seen.add(id);
    if (m.role === "user") {
      if (text.trim()) out.push({ id, role: "user", kind: "text", content: text, citations: [] });
    } else if (m.role === "assistant") {
      const error = data("recall-error");
      if (error) out.push({ id, role: "assistant", kind: "error", content: String(error.message || ""), citations: [] });
      else if (text) out.push({ id, role: "assistant", kind: "text", content: text.replace(/\[(\d+)\]\(#cite-\d+-\d+\)/g, "[$1]"), citations: (data("recall-sources")?.citations || []).slice(0, 12) });
      else out.push({ id, role: "assistant", kind: "stopped", content: "", citations: [] });
    }
  });
  return out;
}

let moving = false;
export async function moveLocalChats(client: QueryClient): Promise<void> {
  if (moving) return;
  let chats: LegacyChat[];
  try {
    if (localStorage.getItem(LEGACY_MOVED)) return;
    chats = JSON.parse(localStorage.getItem(LEGACY_KEY) || "[]") as LegacyChat[];
  } catch {
    return;  // no storage (private mode) or an unreadable list: nothing to move
  }
  const threads = (Array.isArray(chats) ? chats : []).filter((c) => validId(c?.id)).map((c) => ({
    id: c.id, title: (c.title || "").slice(0, 200), about_item: typeof c.aboutItem === "number" ? c.aboutItem : null,
    updated_at: c.updatedAt || undefined, messages: legacyMessages(c.messages || []),
  })).filter((t) => t.messages.length);
  moving = true;
  try {
    const send = (batch: typeof threads) => api("/threads/import", { method: "POST", body: { threads: batch } });
    for (let i = 0; i < threads.length; i += 10) {
      const batch = threads.slice(i, i + 10);
      try {
        await send(batch);
      } catch (err) {
        if (!(err instanceof ApiError && err.status === 422)) throw err;
        // One conversation the server will not take must not hold back the others.
        for (const one of batch) await send([one]).catch((e) => { if (!(e instanceof ApiError && e.status === 422)) throw e; });
      }
    }
    localStorage.setItem(LEGACY_MOVED, "1");
    if (threads.length) client.invalidateQueries({ queryKey: chatsKey });
  } catch {
    // offline or not paired yet: try again the next time the page loads
  } finally {
    moving = false;
  }
}
