import { useInfiniteQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import { Link, useSearchParams } from "react-router";
import { toast } from "sonner";
import { Page, PageHeader } from "@/components/PageHeader";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { api, type Action } from "@/lib/api";
import { useItemParam } from "@/lib/useItemParam";
import { cn, when } from "@/lib/utils";

const TABS = [{ code: "open", name: "待办" }, { code: "done", name: "已完成" }, { code: "dropped", name: "不做了" }];
const MESSAGES: Record<string, string> = { done: "已完成", dropped: "已标为不做", later: "7 天后再提醒", open: "已放回待办" };
const PAGE = 100;
type ActionsPage = { actions: Action[]; counts: Record<string, number> };

export function ActionsPage() {
  const [params, setParams] = useSearchParams();
  const status = params.get("status") || "open";
  const [, openItem] = useItemParam();
  const client = useQueryClient();
  const list = useInfiniteQuery({
    queryKey: ["actions", status],
    queryFn: ({ pageParam }) => api<ActionsPage>(`/actions?status=${status}&limit=${PAGE}&offset=${pageParam}`),
    initialPageParam: 0,
    getNextPageParam: (last, pages) => (last.actions.length === PAGE ? pages.length * PAGE : undefined),
  });
  const data = list.data && { actions: list.data.pages.flatMap((p) => p.actions), counts: list.data.pages[list.data.pages.length - 1].counts };
  const isLoading = list.isLoading;
  const decide = useMutation({
    mutationFn: ({ id, decision }: { id: number; decision: string }) => api(`/actions/${id}`, { method: "POST", body: { decision } }),
    onSuccess: (_, v) => {
      toast(MESSAGES[v.decision]);
      for (const key of ["actions", "item"]) client.invalidateQueries({ queryKey: [key] });  // the item's details show the status too
    },
  });
  const busy = (id: number) => decide.isPending && decide.variables?.id === id;
  return (
    <Page>
      <PageHeader title="行动" subtitle={data ? `从收藏里加入的待办 · 还有 ${data.counts.open ?? 0} 件没做` : "从收藏里加入的待办"} />
      <div className="mt-5 flex gap-1">
        {TABS.map((t) => (
          <button key={t.code} type="button" onClick={() => setParams({ status: t.code })}
            className={cn("h-8 rounded-full px-3.5 text-[13.5px] text-muted hover:bg-black/[0.04]", status === t.code && "bg-ink text-white hover:bg-ink")}>{t.name}</button>
        ))}
      </div>
      <p className="mt-3 text-[12.5px] text-faint">在收藏详情里点「加入待办」的事，3 天后开始提醒，每件最多 2 次；提醒的日子和时间在<Link to="/app/settings" className="text-accent-ink">设置</Link>里改。</p>
      <ul className="mt-3 divide-y divide-line rounded-[var(--radius-card)] border border-line bg-panel">
        {isLoading && <li className="p-4"><Skeleton className="h-5 w-3/4" /></li>}
        {data && data.actions.length === 0 && <li className="p-6 text-center text-[14px] text-muted">{status === "open"
          ? <>还没有待办。打开<Link to="/app/library" className="text-accent-ink">知识库</Link>里的一条收藏，在「可以做的事」旁边点「加入待办」，就会出现在这里。</>
          : "还没有。"}</li>}
        {data?.actions.map((a) => (
          <li key={a.id} className="p-4">
            <p className="text-[15px] leading-relaxed text-ink">{a.text}</p>
            {a.item && (
              <button type="button" onClick={() => openItem(a.item!.id)} className="mt-1 text-left text-[13px] text-muted hover:text-accent-ink">
                来自《{a.item.title}》{a.item.outdated && <Badge tone="warn" className="ml-1">可能已过时</Badge>}
              </button>
            )}
            <div className="mt-2.5 flex flex-wrap items-center gap-2">
              {a.status === "open" ? (
                <>
                  <Button size="sm" disabled={busy(a.id)} onClick={() => decide.mutate({ id: a.id, decision: "done" })}>完成</Button>
                  <Button size="sm" variant="outline" disabled={busy(a.id)} onClick={() => decide.mutate({ id: a.id, decision: "dropped" })}>不做了</Button>
                  <Button size="sm" variant="ghost" disabled={busy(a.id)} onClick={() => decide.mutate({ id: a.id, decision: "later" })}>稍后提醒</Button>
                </>
              ) : (
                <>
                  <span className="text-[12.5px] text-faint">{a.status === "done" ? "完成于" : "放弃于"}{when(a.done_at)}</span>
                  <Button size="sm" variant="ghost" disabled={busy(a.id)} onClick={() => decide.mutate({ id: a.id, decision: "open" })}>放回待办</Button>
                </>
              )}
            </div>
          </li>
        ))}
      </ul>
      {list.hasNextPage && (
        <div className="mt-3 flex justify-center">
          <Button size="sm" variant="outline" disabled={list.isFetchingNextPage} onClick={() => list.fetchNextPage()}>
            {list.isFetchingNextPage ? "加载中…" : "加载更多"}
          </Button>
        </div>
      )}
    </Page>
  );
}
