import { useEffect, useState } from "react";
import { useNavigate } from "react-router";
import { useQuery } from "@tanstack/react-query";
import * as Dialog from "@radix-ui/react-dialog";
import { Command } from "cmdk";
import { BookOpen, CornerDownLeft, Link2, MessageSquare, Network, Search, Sparkles } from "lucide-react";
import { Cover } from "@/components/Cover";
import { PlatformMark } from "@/components/ui/badge";
import { api, query, type Item } from "@/lib/api";
import { newChatId } from "@/lib/chats";
import { MORE_PAGES } from "@/lib/nav";
import { useAddLink } from "@/components/AddLink";
import { useItemParam } from "@/lib/useItemParam";

function useDebounced<T>(value: T, ms: number): T {
  const [v, setV] = useState(value);
  useEffect(() => { const t = setTimeout(() => setV(value), ms); return () => clearTimeout(t); }, [value, ms]);
  return v;
}

/** ⌘K: search the saved items as you type, ask with the typed text, or jump to a page. */
export function CommandMenu({ open, onOpenChange, onAddLink }: { open: boolean; onOpenChange: (open: boolean) => void; onAddLink: () => void }) {
  const [text, setText] = useState("");
  const q = useDebounced(text.trim(), 300);
  const navigate = useNavigate();
  const [, openItem] = useItemParam();
  const { data, isFetching } = useQuery({
    queryKey: ["search", q],
    queryFn: () => api<{ items: Item[] }>(`/search${query({ q, limit: 12 })}`),
    enabled: open && q.length >= 2,
    staleTime: 60_000,
  });
  useEffect(() => { if (!open) setText(""); }, [open]);
  const go = (fn: () => void) => { onOpenChange(false); fn(); };
  const addLink = useAddLink();
  const isLink = /https?:\/\/\S+/.test(text);

  return (
    <Dialog.Root open={open} onOpenChange={onOpenChange}>
      <Dialog.Portal>
        <Dialog.Overlay className="fixed inset-0 z-40 bg-black/25" />
        <Dialog.Content aria-describedby={undefined}
          className="fixed left-1/2 top-[12vh] z-50 w-[calc(100%-24px)] max-w-[640px] -translate-x-1/2 overflow-hidden rounded-2xl border border-line bg-panel shadow-[0_20px_60px_rgba(0,0,0,.18)] outline-none">
          <Dialog.Title className="sr-only">搜索</Dialog.Title>
          <Command shouldFilter={false} loop>
            <div className="flex items-center gap-2 border-b border-line px-4">
              <Search className="size-4 text-faint" />
              <Command.Input value={text} onValueChange={setText} placeholder="搜索收藏，或输入一个问题…"
                className="h-13 flex-1 bg-transparent text-[15px] outline-none placeholder:text-faint" />
              {isFetching && <span className="text-xs text-faint">搜索中…</span>}
            </div>
            <Command.List className="scroll-quiet max-h-[60vh] overflow-y-auto p-2">
              {isLink && (
                <Command.Group heading="收藏" className="text-xs text-faint [&_[cmdk-group-heading]]:px-2 [&_[cmdk-group-heading]]:py-1.5">
                  <Command.Item value="add" onSelect={() => go(() => addLink.mutate(text.trim()))}
                    className="flex cursor-pointer items-center gap-3 rounded-lg px-3 py-2.5 text-[14px] text-ink data-[selected=true]:bg-accent-soft">
                    <Link2 className="size-4 text-accent" /> 把这个链接添加到第二大脑
                    <CornerDownLeft className="ml-auto size-3.5 text-faint" />
                  </Command.Item>
                </Command.Group>
              )}
              {text.trim() && !isLink && (
                <Command.Group heading="提问" className="text-xs text-faint [&_[cmdk-group-heading]]:px-2 [&_[cmdk-group-heading]]:py-1.5">
                  <Command.Item value="ask" onSelect={() => go(() => navigate(`/app/chat/${newChatId()}?q=${encodeURIComponent(text.trim())}`))}
                    className="flex cursor-pointer items-center gap-3 rounded-lg px-3 py-2.5 text-[14px] text-ink data-[selected=true]:bg-accent-soft">
                    <Sparkles className="size-4 text-accent" /> 问 Recall：「{text.trim()}」
                    <CornerDownLeft className="ml-auto size-3.5 text-faint" />
                  </Command.Item>
                </Command.Group>
              )}
              {data && data.items.length > 0 && (
                <Command.Group heading="相关收藏" className="text-xs text-faint [&_[cmdk-group-heading]]:px-2 [&_[cmdk-group-heading]]:py-1.5">
                  {data.items.map((item) => (
                    <Command.Item key={item.id} value={`item-${item.id}`} onSelect={() => go(() => openItem(item.id))}
                      className="flex cursor-pointer items-center gap-3 rounded-lg px-3 py-2 data-[selected=true]:bg-black/[0.04]">
                      <Cover item={item} className="h-9 w-16 shrink-0 rounded-md" />
                      <div className="min-w-0">
                        <div className="truncate text-[14px] text-ink">{item.title}</div>
                        <div className="flex items-center gap-2"><PlatformMark platform={item.platform} />
                          {item.match && <span className="truncate text-xs text-muted">{item.match.text}</span>}</div>
                      </div>
                    </Command.Item>
                  ))}
                </Command.Group>
              )}
              {q.length >= 2 && data && data.items.length === 0 && !isFetching && (
                <div className="px-3 py-6 text-center text-sm text-muted">没有找到相关收藏</div>
              )}
              {!text.trim() && (
                <Command.Group heading="前往" className="text-xs text-faint [&_[cmdk-group-heading]]:px-2 [&_[cmdk-group-heading]]:py-1.5">
                  <Command.Item value="chat" onSelect={() => go(() => navigate(`/app/chat/${newChatId()}`))}
                    className="flex cursor-pointer items-center gap-3 rounded-lg px-3 py-2.5 text-[14px] data-[selected=true]:bg-black/[0.04]">
                    <MessageSquare className="size-4 text-muted" /> 新对话
                  </Command.Item>
                  <Command.Item value="add-link" onSelect={() => go(onAddLink)}
                    className="flex cursor-pointer items-center gap-3 rounded-lg px-3 py-2.5 text-[14px] data-[selected=true]:bg-black/[0.04]">
                    <Link2 className="size-4 text-muted" /> 添加链接
                  </Command.Item>
                  {[{ to: "/app/library", label: "知识库", icon: BookOpen }, { to: "/app/graph", label: "知识图谱", icon: Network }, ...MORE_PAGES].map(({ to, label, icon: Icon }) => (
                    <Command.Item key={to} value={to} onSelect={() => go(() => navigate(to))}
                      className="flex cursor-pointer items-center gap-3 rounded-lg px-3 py-2.5 text-[14px] data-[selected=true]:bg-black/[0.04]">
                      <Icon className="size-4 text-muted" /> {label}
                    </Command.Item>
                  ))}
                </Command.Group>
              )}
            </Command.List>
          </Command>
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}
