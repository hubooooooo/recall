import { useEffect, useMemo, useRef, useState, type ComponentProps } from "react";
import { Link, Navigate, useNavigate, useParams, useSearchParams } from "react-router";
import { useQuery } from "@tanstack/react-query";
import {
  ActionBarPrimitive, AssistantRuntimeProvider, ComposerPrimitive, MessagePrimitive, ThreadPrimitive, useLocalRuntime,
  type ChatModelAdapter, type ThreadMessage, type ThreadMessageLike,
} from "@assistant-ui/react";
import { MarkdownTextPrimitive } from "@assistant-ui/react-markdown";
import remarkGfm from "remark-gfm";
import { ArrowUp, Check, Copy, History, LoaderCircle, SquarePen, Square, X } from "lucide-react";
import { Cover } from "@/components/Cover";
import { PlatformMark } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { api, askStream, type Citation, type ItemDetail } from "@/lib/api";
import { getChat, newChatId, saveChat, useChats } from "@/lib/chats";
import { Sheet } from "@/components/ui/sheet";
import { useItemParam } from "@/lib/useItemParam";
import { clip } from "@/lib/utils";

/** /app/chat starts a new conversation (keeping ?about= and ?q=). */
export function ChatIndex() {
  const [params] = useSearchParams();
  const rest = params.toString();
  return <Navigate replace to={`/app/chat/${newChatId()}${rest ? `?${rest}` : ""}`} />;
}

export function ChatPage() {
  const { chatId = "" } = useParams();
  return <ChatThread key={chatId} chatId={chatId} />;
}

// [n] in an answer becomes a link the renderer draws as a citation chip: #cite-<n>-<item id>
function linkCitations(text: string, citations: Citation[]): string {
  const byN = new Map(citations.map((c) => [c.n, c.item_id]));
  return text.replace(/\[(\d+)\](?!\()/g, (m, n) => (byN.has(Number(n)) ? `[${n}](#cite-${n}-${byN.get(Number(n))})` : m));
}

function toLike(m: ThreadMessage): ThreadMessageLike {
  return { id: m.id, role: m.role, content: m.content as ThreadMessageLike["content"] };
}

function ChatThread({ chatId }: { chatId: string }) {
  const [params, setParams] = useSearchParams();
  const record = useMemo(() => getChat(chatId), [chatId]);
  const aboutParam = params.get("about");
  const about = useRef<number | null>(record?.aboutItem ?? (aboutParam && /^\d+$/.test(aboutParam) ? Number(aboutParam) : null));

  const adapter = useMemo<ChatModelAdapter>(() => ({
    async *run({ messages, abortSignal }) {
      const last = messages[messages.length - 1];
      const question = last.content.map((p) => (p.type === "text" ? p.text : "")).join("\n").trim();
      const status = (message: string, titles: string[] = []) =>
        ({ content: [{ type: "data" as const, name: "recall-status", data: { message, titles } }] });
      yield status("正在你的收藏里查找…");
      try {
        for await (const event of askStream(question, about.current, abortSignal)) {
          if (event.type === "status") yield status(event.message);
          else if (event.type === "sources") yield status(`找到 ${event.count} 条相关收藏，正在整理回答…`, event.titles);
          else if (event.type === "error") {
            yield { content: [{ type: "data" as const, name: "recall-error", data: { message: event.message } }] };
            return;
          } else if (event.type === "answer") {
            yield {
              content: [
                { type: "text" as const, text: linkCitations(event.answer_zh, event.citations) },
                ...(event.citations.length ? [{ type: "data" as const, name: "recall-sources", data: { citations: event.citations } }] : []),
              ],
            };
            return;
          }
        }
      } catch (err) {
        if (abortSignal.aborted) return;
        yield { content: [{ type: "data" as const, name: "recall-error", data: { message: (err as Error).message || "回答失败，请稍后再试" } }] };
      }
    },
  }), []);

  const runtime = useLocalRuntime(adapter, { initialMessages: record?.messages });

  // Keep the conversation on this device once a reply has settled.
  useEffect(() => runtime.thread.subscribe(() => {
    const state = runtime.thread.getState();
    if (state.isRunning || !state.messages.length) return;
    const first = state.messages.find((m) => m.role === "user");
    const title = first ? first.content.map((p) => (p.type === "text" ? p.text : "")).join(" ") : "";
    saveChat({ id: chatId, title: clip(title, 28), updatedAt: Date.now(), aboutItem: about.current, messages: state.messages.map(toLike) });
  }), [runtime, chatId]);

  // Arrived with a question (from search): ask it right away.
  useEffect(() => {
    const q = params.get("q");
    if (q && !record) {
      runtime.thread.append(q);
      setParams((p) => { const n = new URLSearchParams(p); n.delete("q"); return n; }, { replace: true });
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  return (
    <AssistantRuntimeProvider runtime={runtime}>
      <ThreadPrimitive.Root className="flex h-full flex-col">
        <MobileChatBar current={chatId} />
        <ThreadPrimitive.Viewport className="scroll-quiet flex flex-1 flex-col overflow-y-auto">
          <div className="mx-auto w-full max-w-[780px] flex-1 px-4 pt-8 sm:px-6">
            <ThreadPrimitive.Empty><Welcome /></ThreadPrimitive.Empty>
            <ThreadPrimitive.Messages>
              {({ message }) => (message.role === "user" ? <UserMessage /> : <AssistantMessage />)}
            </ThreadPrimitive.Messages>
          </div>
          <ThreadPrimitive.ViewportFooter className="sticky bottom-0 bg-gradient-to-t from-bg via-bg/95 to-bg/0 pt-6">
            <div className="mx-auto w-full max-w-[780px] px-4 pb-4 sm:px-6">
              <Composer about={about} />
            </div>
          </ThreadPrimitive.ViewportFooter>
        </ThreadPrimitive.Viewport>
      </ThreadPrimitive.Root>
    </AssistantRuntimeProvider>
  );
}

// ---------------------------------------------------------------- welcome

type MapData = { hot: { id: number; name: string }[] };

function Welcome() {
  const { data } = useQuery({ queryKey: ["map"], queryFn: () => api<MapData>("/map"), staleTime: 300_000 });
  const hot = (data?.hot || []).slice(0, 2).map((t) => `「${t.name}」这个主题，我收藏的内容都怎么说？`);
  const prompts = [...hot, "我收藏的内容里，有哪些观点是互相矛盾的？", "最近一周我都收藏了些什么？帮我梳理一下"].slice(0, 4);
  return (
    <div className="flex flex-col items-center pb-10 pt-[10vh] text-center">
      <span className="grid size-12 place-items-center rounded-2xl bg-ink text-lg font-semibold text-white">R</span>
      <h1 className="mt-5 text-[26px] font-semibold tracking-tight text-ink">想问问你的收藏什么？</h1>
      <p className="mt-2 text-[14.5px] text-muted">我只根据你收藏过的内容回答，每句话都标出处</p>
      <div className="mt-8 grid w-full max-w-[640px] gap-2 sm:grid-cols-2">
        {prompts.map((p) => (
          <ThreadPrimitive.Suggestion key={p} prompt={p} send asChild>
            <button type="button" className="rounded-xl border border-line bg-panel px-4 py-3 text-left text-[14px] leading-snug text-ink-2 hover:border-line-strong hover:text-ink">{p}</button>
          </ThreadPrimitive.Suggestion>
        ))}
      </div>
    </div>
  );
}

// ---------------------------------------------------------------- messages

function UserMessage() {
  return (
    <MessagePrimitive.Root className="mb-6 flex justify-end">
      <div className="max-w-[85%] rounded-2xl rounded-br-md bg-[#EFEEEA] px-4 py-2.5 text-[15px] leading-relaxed text-ink">
        <MessagePrimitive.Parts />
      </div>
    </MessagePrimitive.Root>
  );
}

function AssistantMessage() {
  return (
    <MessagePrimitive.Root className="group mb-8 flex gap-3">
      <span className="mt-0.5 grid size-7 shrink-0 place-items-center rounded-lg bg-ink text-[12px] font-semibold text-white">R</span>
      <div className="min-w-0 flex-1">
        <MessagePrimitive.Parts components={{
          Text: AnswerText,
          data: { by_name: { "recall-status": StatusPart, "recall-sources": SourcesPart, "recall-error": ErrorPart } },
        }} />
        <ActionBarPrimitive.Root hideWhenRunning autohide="not-last" className="mt-2 flex gap-1 opacity-0 transition-opacity group-hover:opacity-100 data-[floating]:opacity-100">
          <ActionBarPrimitive.Copy asChild>
            <Button variant="ghost" size="icon-sm" aria-label="复制回答">
              <MessagePrimitive.If copied><Check /></MessagePrimitive.If>
              <MessagePrimitive.If copied={false}><Copy /></MessagePrimitive.If>
            </Button>
          </ActionBarPrimitive.Copy>
        </ActionBarPrimitive.Root>
      </div>
    </MessagePrimitive.Root>
  );
}

function AnswerText() {
  return <MarkdownTextPrimitive className="md" remarkPlugins={[remarkGfm]} components={{ a: CiteLink }} />;
}

function CiteLink({ href, children, ...rest }: ComponentProps<"a">) {
  const [, openItem] = useItemParam();
  const m = href?.match(/^#cite-(\d+)-(\d+)$/);
  if (m) {
    return (
      <button type="button" onClick={() => openItem(Number(m[2]))} title="打开这条出处"
        className="mx-0.5 inline-grid h-[18px] min-w-[18px] -translate-y-px place-items-center rounded-[5px] bg-accent-soft px-1 align-middle font-sans text-[11px] font-medium text-accent-ink hover:bg-accent hover:text-white">
        {m[1]}
      </button>
    );
  }
  return <a href={href} target="_blank" rel="noopener noreferrer" {...rest}>{children}</a>;
}

function StatusPart({ data }: { data: { message: string; titles?: string[] } }) {
  return (
    <div className="flex items-start gap-2 text-[14px] text-muted">
      <LoaderCircle className="mt-0.5 size-4 shrink-0 animate-spin text-accent" />
      <div>
        <div>{data.message}</div>
        {data.titles && data.titles.length > 0 && (
          <div className="mt-1.5 flex flex-wrap gap-1.5">
            {data.titles.map((t) => <span key={t} className="max-w-56 truncate rounded-md bg-black/[0.04] px-2 py-0.5 text-xs text-muted">{t}</span>)}
          </div>
        )}
      </div>
    </div>
  );
}

function ErrorPart({ data }: { data: { message: string } }) {
  return <div className="rounded-lg bg-[#FBE9E7] px-3 py-2 text-[14px] text-bad">{data.message}</div>;
}

function SourcesPart({ data }: { data: { citations: Citation[] } }) {
  const [, openItem] = useItemParam();
  return (
    <div className="mt-4">
      <div className="mb-2 text-xs text-faint">出处 · {data.citations.length} 条收藏</div>
      <div className="grid gap-2 sm:grid-cols-2">
        {data.citations.map((c) => (
          <div key={c.n} className="flex gap-3 rounded-xl border border-line bg-panel p-2.5 hover:border-line-strong">
            <button type="button" onClick={() => openItem(c.item_id)} className="shrink-0">
              <Cover item={{ id: c.item_id, cover_url: "local", platform: c.platform }} className="h-[54px] w-[96px] rounded-md" />
            </button>
            <div className="min-w-0 flex-1">
              <button type="button" onClick={() => openItem(c.item_id)} className="line-clamp-2 text-left text-[13.5px] font-medium leading-snug text-ink hover:text-accent-ink">
                <span className="mr-1 text-accent-ink">[{c.n}]</span>{c.title}
              </button>
              <div className="mt-1 flex items-center gap-2">
                <PlatformMark platform={c.platform} />
                {c.clock && c.url && <a href={c.url} target="_blank" rel="noopener noreferrer" className="text-xs text-accent-ink hover:underline">{c.clock} 处 ↗</a>}
              </div>
              {c.quote && <p className="mt-1 line-clamp-2 text-xs leading-relaxed text-muted">「{c.quote}」</p>}
            </div>
          </div>
        ))}
      </div>
    </div>
  );
}

// ---------------------------------------------------------------- composer

function Composer({ about }: { about: React.MutableRefObject<number | null> }) {
  const [params, setParams] = useSearchParams();
  const aboutId = about.current;
  const { data } = useQuery({ queryKey: ["item", aboutId], queryFn: () => api<ItemDetail>(`/items/${aboutId}`), enabled: aboutId !== null });
  const clearAbout = () => {
    about.current = null;
    if (params.has("about")) setParams((p) => { const n = new URLSearchParams(p); n.delete("about"); return n; }, { replace: true });
  };
  return (
    <div>
      {aboutId !== null && data && (
        <div className="mb-2 flex items-center gap-2 text-[13px] text-muted">
          <span className="rounded-md bg-accent-soft px-2 py-1 text-accent-ink">只问这一条：{clip(data.item.title, 30)}</span>
          <button type="button" onClick={clearAbout} aria-label="不再限定这一条" className="grid size-6 place-items-center rounded-md hover:bg-black/[0.05]"><X className="size-3.5" /></button>
        </div>
      )}
      <ComposerPrimitive.Root className="flex items-end gap-2 rounded-2xl border border-line-strong bg-panel p-2 shadow-[0_4px_20px_rgba(0,0,0,.05)] focus-within:border-accent/50">
        <ComposerPrimitive.Input rows={1} autoFocus placeholder="问问你的收藏…"
          className="max-h-40 min-h-10 flex-1 resize-none bg-transparent px-2.5 py-2 text-[15px] leading-relaxed text-ink outline-none placeholder:text-faint" />
        <ThreadPrimitive.If running={false}>
          <ComposerPrimitive.Send asChild><Button size="icon" variant="default" aria-label="发送"><ArrowUp /></Button></ComposerPrimitive.Send>
        </ThreadPrimitive.If>
        <ThreadPrimitive.If running>
          <ComposerPrimitive.Cancel asChild><Button size="icon" variant="outline" aria-label="停止"><Square className="fill-current" /></Button></ComposerPrimitive.Cancel>
        </ThreadPrimitive.If>
      </ComposerPrimitive.Root>
      <p className="mt-2 hidden text-center text-[11.5px] text-faint md:block">回车发送，Shift+回车换行 · 每个问题都会重新在你的收藏里查找，回答只来自你收藏过的内容</p>
    </div>
  );
}

// ---------------------------------------------------------------- phones: history and a new conversation

function MobileChatBar({ current }: { current: string }) {
  const [open, setOpen] = useState(false);
  const chats = useChats();
  const navigate = useNavigate();
  return (
    <div className="flex h-12 shrink-0 items-center justify-between border-b border-line px-2 md:hidden">
      <Button variant="ghost" size="sm" onClick={() => setOpen(true)}><History /> 历史</Button>
      <span className="text-[15px] font-medium">对话</span>
      <Button variant="ghost" size="sm" onClick={() => navigate(`/app/chat/${newChatId()}`)}><SquarePen /> 新对话</Button>
      <Sheet open={open} onOpenChange={setOpen} title="历史对话">
        <div className="scroll-quiet flex-1 overflow-y-auto px-4 pb-6 pt-14">
          <h2 className="mb-3 text-[17px] font-semibold">历史对话</h2>
          {chats.length === 0 && <p className="text-[14px] text-muted">还没有对话</p>}
          <ul className="divide-y divide-line">
            {chats.map((c) => (
              <li key={c.id}>
                <Link to={`/app/chat/${c.id}`} onClick={() => setOpen(false)}
                  className={`block py-3 text-[15px] ${c.id === current ? "font-medium text-ink" : "text-ink-2"}`}>{c.title || "新对话"}</Link>
              </li>
            ))}
          </ul>
        </div>
      </Sheet>
    </div>
  );
}
