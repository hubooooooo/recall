import { Suspense, useEffect, useState } from "react";
import { NavLink, Outlet, useLocation, useNavigate } from "react-router";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { Ellipsis, Plus, RefreshCw, Search, Trash2 } from "lucide-react";
import { AddLinkDialog } from "@/components/AddLink";
import { CommandMenu } from "@/components/CommandMenu";
import { PageError } from "@/components/PageError";
import { ItemDrawer } from "@/components/ItemDrawer";
import { Logo } from "@/components/Logo";
import { Tooltip } from "@/components/ui/tooltip";
import { chatsKey, moveLocalChats, newChatId, removeChat, useChatList } from "@/lib/chats";
import { grabAll } from "@/lib/grab";
import { MORE_PAGES, NAV, SYSTEM, TABS, WORK } from "@/lib/nav";
import { cn } from "@/lib/utils";

const navItem = ({ isActive }: { isActive: boolean }) => cn("flex h-9 items-center gap-2.5 rounded-[10px] px-3 text-[14px] text-ink-2 hover:bg-black/[0.04]",
  isActive && "bg-panel font-medium text-ink shadow-[0_1px_2px_rgba(0,0,0,.06)]");

export function AppShell() {
  const [searchOpen, setSearchOpen] = useState(false);
  const [addOpen, setAddOpen] = useState(false);
  const location = useLocation();
  const client = useQueryClient();

  // Conversations this browser kept before the server did are copied over once.
  useEffect(() => { void moveLocalChats(client); }, [client]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") { e.preventDefault(); setSearchOpen((o) => !o); }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  return (
    <div className="flex h-full">
      <aside className="hidden w-[256px] shrink-0 flex-col border-r border-line bg-sidebar md:flex">
        <div className="flex h-14 items-center gap-2 px-4">
          <Logo className="size-8 rounded-[10px]" />
          <span className="text-[15px] font-semibold">Recall</span>
        </div>
        <div className="flex gap-1.5 px-3">
          <button type="button" onClick={() => setSearchOpen(true)}
            className="flex h-9 min-w-0 flex-1 items-center gap-2 rounded-[10px] border border-line bg-panel px-3 text-sm text-faint hover:border-line-strong">
            <Search className="size-4" /> 搜索收藏
            <kbd className="ml-auto rounded border border-line px-1.5 font-sans text-[11px] text-faint">⌘K</kbd>
          </button>
          <Tooltip content="添加链接">
            <button type="button" aria-label="添加链接" onClick={() => setAddOpen(true)}
              className="grid size-9 shrink-0 place-items-center rounded-[10px] border border-line bg-panel text-muted hover:border-line-strong hover:text-ink"><Plus className="size-4" /></button>
          </Tooltip>
        </div>
        <GrabButton />
        <nav className="mt-3 space-y-0.5 px-3">
          {NAV.map(({ to, label, icon: Icon }) => <NavLink key={to} to={to} className={navItem}><Icon className="size-4" /> {label}</NavLink>)}
        </nav>
        <nav className="mt-3 space-y-0.5 border-t border-line px-3 pt-3">
          {WORK.map(({ to, label, icon: Icon }) => <NavLink key={to} to={to} className={navItem}><Icon className="size-4" /> {label}</NavLink>)}
        </nav>
        <RecentChats active={location.pathname} />
        <nav className="space-y-0.5 border-t border-line px-3 py-3">
          {SYSTEM.map(({ to, label, icon: Icon }) => <NavLink key={to} to={to} className={navItem}><Icon className="size-4" /> {label}</NavLink>)}
        </nav>
      </aside>

      <div className="flex min-w-0 flex-1 flex-col">
        <main className="min-h-0 flex-1">
          <PageError resetKey={location.key}>
            <Suspense fallback={<div className="grid h-full place-items-center text-[14px] text-faint">加载中…</div>}>
              <Outlet context={{ openSearch: () => setSearchOpen(true), addLink: () => setAddOpen(true) }} />
            </Suspense>
          </PageError>
        </main>
        <MobileTabs onSearch={() => setSearchOpen(true)} />
      </div>

      <CommandMenu open={searchOpen} onOpenChange={setSearchOpen} onAddLink={() => setAddOpen(true)} />
      <AddLinkDialog open={addOpen} onOpenChange={setAddOpen} />
      <ItemDrawer />
    </div>
  );
}

/** 抓取一下: new favourites from every platform, without leaving the page. */
function GrabButton() {
  const navigate = useNavigate();
  const client = useQueryClient();
  const grab = useMutation({
    mutationFn: grabAll,
    onSuccess: () => {
      toast("开始抓取，读到的新收藏会陆续出现", { action: { label: "看进度", onClick: () => navigate("/app/sources") } });
      setTimeout(() => client.invalidateQueries({ queryKey: ["sources"] }), 8000);
    },
    onError: (e) => toast((e as Error).message),
  });
  return (
    <div className="px-3 pt-1.5">
      <button type="button" disabled={grab.isPending} onClick={() => grab.mutate()}
        className="flex h-9 w-full items-center justify-center gap-2 rounded-[10px] bg-ink text-sm text-white hover:opacity-90 disabled:opacity-60">
        <RefreshCw className={cn("size-4", grab.isPending && "animate-spin")} /> 抓取一下
      </button>
    </div>
  );
}

function RecentChats({ active }: { active: string }) {
  const { chats } = useChatList();
  const navigate = useNavigate();
  const client = useQueryClient();
  const refresh = () => client.invalidateQueries({ queryKey: chatsKey });
  const remove = async (id: string, here: boolean) => {
    try {
      const restore = await removeChat(id);
      if (here) navigate(`/app/chat/${newChatId()}`);
      toast("已删除这段对话", { action: { label: "撤销", onClick: () => { restore().then(refresh, () => toast("没能恢复这段对话")); } } });
    } catch {
      toast("没有删掉，请稍后再试");
    }
    refresh();
  };
  return (
    <div className="mt-5 flex min-h-0 flex-1 flex-col px-3">
      <div className="flex items-center justify-between px-3 pb-1.5">
        <span className="text-[11px] text-faint">最近对话</span>
        <Tooltip content="新对话">
          <button type="button" aria-label="新对话" onClick={() => navigate(`/app/chat/${newChatId()}`)}
            className="grid size-6 place-items-center rounded-md text-muted hover:bg-black/[0.05] hover:text-ink"><Plus className="size-4" /></button>
        </Tooltip>
      </div>
      <div className="scroll-quiet min-h-0 flex-1 space-y-0.5 overflow-y-auto">
        {chats.length === 0 && <p className="px-3 text-[12.5px] text-faint">还没有对话</p>}
        {chats.map((c) => {
          const here = active === `/app/chat/${c.id}`;
          return (
            <div key={c.id} className={cn("group flex items-center rounded-[10px] hover:bg-black/[0.04]", here && "bg-black/[0.05]")}>
              <NavLink to={`/app/chat/${c.id}`} className="min-w-0 flex-1 truncate px-3 py-1.5 text-[13px] text-ink-2">{c.title || "新对话"}</NavLink>
              <button type="button" aria-label="删除这段对话" onClick={() => { void remove(c.id, here); }}
                className="mr-1 hidden size-6 place-items-center rounded-md text-faint hover:text-bad group-hover:grid [@media(hover:none)]:grid"><Trash2 className="size-3.5" /></button>
            </div>
          );
        })}
      </div>
    </div>
  );
}

function MobileTabs({ onSearch }: { onSearch: () => void }) {
  const { pathname } = useLocation();
  const tab = "flex flex-1 flex-col items-center gap-0.5 py-1.5 text-[11px]";
  const inMore = pathname === "/app/more" || MORE_PAGES.some((p) => pathname.startsWith(p.to));
  return (
    <nav className="safe-bottom flex border-t border-line bg-panel/95 backdrop-blur md:hidden" aria-label="主导航">
      {TABS.map(({ to, label, icon: Icon }) => (
        <NavLink key={to} to={to} className={({ isActive }) => cn(tab, isActive ? "text-ink" : "text-faint")}>
          <Icon className="size-5" /> {label === "知识图谱" ? "图谱" : label}
        </NavLink>
      ))}
      <button type="button" onClick={onSearch} className={cn(tab, "text-faint")}><Search className="size-5" /> 搜索</button>
      <NavLink to="/app/more" className={cn(tab, inMore ? "text-ink" : "text-faint")}><Ellipsis className="size-5" /> 更多</NavLink>
    </nav>
  );
}
