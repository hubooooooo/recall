import { useSyncExternalStore } from "react";
import type { ThreadMessageLike } from "@assistant-ui/react";

// Conversations are kept on this device only (localStorage); Recall's server keeps none.
export type ChatRecord = { id: string; title: string; updatedAt: number; aboutItem?: number | null; messages: ThreadMessageLike[] };

const KEY = "recall.chats.v1";
const MAX_CHATS = 50;
const listeners = new Set<() => void>();
let cache: ChatRecord[] | null = null;

function read(): ChatRecord[] {
  if (cache) return cache;
  try {
    cache = JSON.parse(localStorage.getItem(KEY) || "[]") as ChatRecord[];
  } catch {
    cache = [];
  }
  return cache;
}

function write(list: ChatRecord[]) {
  cache = list.slice(0, MAX_CHATS);
  try {
    localStorage.setItem(KEY, JSON.stringify(cache));
  } catch {
    /* storage full or private mode: keep the in-memory copy */
  }
  listeners.forEach((fn) => fn());
}

export const newChatId = () => `c${Date.now().toString(36)}${Math.random().toString(36).slice(2, 6)}`;
export const getChat = (id: string) => read().find((c) => c.id === id) || null;

export function saveChat(record: ChatRecord) {
  write([record, ...read().filter((c) => c.id !== record.id)].sort((a, b) => b.updatedAt - a.updatedAt));
}

export function deleteChat(id: string) {
  write(read().filter((c) => c.id !== id));
}

export function useChats(): ChatRecord[] {
  return useSyncExternalStore((fn) => { listeners.add(fn); return () => listeners.delete(fn); }, read, read);
}

// Another tab changed the list: drop the cached copy so this tab never writes a stale list back.
if (typeof window !== "undefined") {
  window.addEventListener("storage", (e) => {
    if (e.key !== KEY && e.key !== null) return;
    cache = null;
    listeners.forEach((fn) => fn());
  });
}

// Answers that finish after their page was left are saved here; the page shows them when it comes back.
const pending = new Set<string>();
const finished = new Map<string, number>();
export const isAnswerPending = (id: string) => pending.has(id);
export const finishedRevision = (id: string) => finished.get(id) || 0;
export function markAnswerPending(id: string, on: boolean) {
  if (on) pending.add(id); else pending.delete(id);
  listeners.forEach((fn) => fn());
}
export function saveFinishedAnswer(record: ChatRecord) {
  finished.set(record.id, finishedRevision(record.id) + 1);
  saveChat(record);
}
