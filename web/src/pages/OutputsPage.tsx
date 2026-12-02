import { useEffect, useState } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { ArrowRight, Check, Copy, LoaderCircle, Pencil, Trash2 } from "lucide-react";
import { CitedMarkdown } from "@/components/CitedMarkdown";
import { Confirm } from "@/components/Confirm";
import { Page, PageHeader } from "@/components/PageHeader";
import { Badge, PlatformMark } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { api, type Output, type OutputOptions, type OutputSummary } from "@/lib/api";
import { useItemParam } from "@/lib/useItemParam";
import { cn, platformName, when } from "@/lib/utils";

const HINTS: Record<string, string> = {
  write: "以你收藏的内容为素材写初稿，每个观点都标出处。可以只选主题，也可以写具体要求，比如「写给刚入门的人」。",
  course: "把一个主题整理成教案、课件提纲或分享稿，知识点都标出处。",
  think: "写下你在想的问题或要做的决定，会把收藏里相关的观点，包括互相矛盾的，都翻出来一起讨论，不替你下结论。",
  review: "看你的关注点和观点在这段时间里怎么变化。可以限定一个主题。",
};
const PLACEHOLDER: Record<string, string> = {
  think: "比如：要不要从公司辞职，全职做 AI 内容？", review: "可以不写，比如：重点看我对 AI 的看法有什么变化",
};
const STATUS: Record<string, { text: string; tone: "accent" | "muted" | "bad" | "good" }> = {
  generating: { text: "生成中", tone: "accent" }, draft: { text: "草稿", tone: "muted" }, final: { text: "已定稿", tone: "good" }, failed: { text: "失败", tone: "bad" },
};
const field = "h-10 w-full rounded-[10px] border border-line-strong bg-panel px-3 text-[14.5px] outline-none focus:border-accent/60";

export function OutputsPage() {
  const [params] = useSearchParams();
  const navigate = useNavigate();
  const { data: options } = useQuery({ queryKey: ["output-options"], queryFn: () => api<OutputOptions>("/outputs/options") });
  const { data: history } = useQuery({ queryKey: ["outputs"], queryFn: () => api<OutputSummary[]>("/outputs") });
  const [kind, setKind] = useState(params.get("kind") || "write");
  const [form, setForm] = useState("");
  const [topic, setTopic] = useState(params.get("topic") || "");
  const [period, setPeriod] = useState("");
  const [request, setRequest] = useState("");
  const current = options?.kinds.find((k) => k.code === kind);
  useEffect(() => { if (current) setForm(current.forms[0]); }, [current]);
  const start = useMutation({
    mutationFn: () => api<{ id: number }>("/outputs", { method: "POST", body: {
      kind, form, request: request.trim(), topic_id: topic ? Number(topic) : null,
      period_days: kind === "review" && period ? Number(period) : null } }),
    onSuccess: (out) => navigate(`/app/outputs/${out.id}`),
    onError: (err) => toast((err as Error).message),
  });

  return (
    <Page>
      <PageHeader title="输出" subtitle="用你的收藏来写东西、做课件、想问题、做复盘" />
      <form className="mt-6 space-y-4 rounded-[var(--radius-card)] border border-line bg-panel p-5" onSubmit={(e) => { e.preventDefault(); start.mutate(); }}>
        <div className="flex flex-wrap gap-1.5">
          {options?.kinds.map((k) => (
            <button key={k.code} type="button" onClick={() => setKind(k.code)}
              className={cn("h-9 rounded-full border border-line px-4 text-[14px] text-ink-2 hover:border-line-strong", kind === k.code && "border-ink bg-ink text-white")}>{k.name}</button>
          ))}
        </div>
        <p className="text-[13px] leading-relaxed text-muted">{HINTS[kind]}</p>
        <div className="grid gap-3 sm:grid-cols-3">
          {current && current.forms.length > 1 && (
            <label className="block text-[12.5px] text-muted">形式
              <select className={cn(field, "mt-1")} value={form} onChange={(e) => setForm(e.target.value)}>{current.forms.map((f) => <option key={f}>{f}</option>)}</select>
            </label>
          )}
          <label className="block text-[12.5px] text-muted">主题
            <select className={cn(field, "mt-1")} value={topic} onChange={(e) => setTopic(e.target.value)}>
              <option value="">不限主题</option>
              {options?.topics.map((t) => <option key={t.id} value={t.id}>{t.name}（{t.item_count}）</option>)}
            </select>
          </label>
          {kind === "review" && (
            <label className="block text-[12.5px] text-muted">时间范围
              <select className={cn(field, "mt-1")} value={period} onChange={(e) => setPeriod(e.target.value)}>
                {options?.periods.map((p) => <option key={p.name} value={p.days ?? ""}>{p.name}</option>)}
              </select>
            </label>
          )}
        </div>
        <label className="block text-[12.5px] text-muted">要求
          <textarea rows={3} maxLength={2000} value={request} onChange={(e) => setRequest(e.target.value)}
            placeholder={PLACEHOLDER[kind] || "可以不写，比如：写给完全不懂技术的家长"}
            className="mt-1 w-full resize-y rounded-[10px] border border-line-strong bg-panel px-3 py-2 text-[14.5px] leading-relaxed outline-none focus:border-accent/60" />
        </label>
        <Button type="submit" disabled={start.isPending}>{start.isPending ? "正在开始…" : "开始生成"}</Button>
      </form>

      <h2 className="mb-2 mt-8 text-[13px] font-medium text-faint">历史草稿</h2>
      <div className="divide-y divide-line rounded-[var(--radius-card)] border border-line bg-panel">
        {history && history.length === 0 && <p className="p-6 text-center text-[14px] text-muted">还没有草稿。</p>}
        {history?.map((o) => (
          <Link key={o.id} to={`/app/outputs/${o.id}`} className="flex items-center gap-3 px-4 py-3 hover:bg-black/[0.02]">
            <span className="min-w-0 flex-1 truncate text-[14.5px] text-ink">{o.title || o.request || `${o.kind_name || ""} · ${o.form}`}</span>
            <Badge>{o.form || o.kind_name}</Badge>
            <Badge tone={STATUS[o.status]?.tone}>{STATUS[o.status]?.text || o.status}</Badge>
            <span className="w-16 shrink-0 text-right text-[12.5px] text-faint">{when(o.created_at)}</span>
          </Link>
        ))}
      </div>
    </Page>
  );
}

export function OutputPage() {
  const { outputId = "" } = useParams();
  const navigate = useNavigate();
  const client = useQueryClient();
  const [, openItem] = useItemParam();
  const { data: o, isLoading, error } = useQuery({
    queryKey: ["output", outputId],
    queryFn: () => api<Output>(`/outputs/${outputId}`),
    refetchInterval: (q) => (q.state.data?.status === "generating" ? 4000 : false),
  });
  const [editing, setEditing] = useState(false);
  const [title, setTitle] = useState("");
  const [body, setBody] = useState("");
  const [feedback, setFeedback] = useState("");
  const [confirmDelete, setConfirmDelete] = useState(false);
  const refresh = () => client.invalidateQueries({ queryKey: ["output", outputId] });
  const call = (path: string, method = "POST", payload?: unknown) => api(`/outputs/${outputId}${path}`, { method, body: payload });
  const revise = useMutation({ mutationFn: () => call("/revise", "POST", { feedback: feedback.trim() }), onSuccess: () => { setFeedback(""); refresh(); }, onError: (e) => toast((e as Error).message) });
  const save = useMutation({ mutationFn: () => call("", "PATCH", { title, body }), onSuccess: () => { toast("已保存"); setEditing(false); refresh(); } });
  const finalize = useMutation({ mutationFn: () => call("/final"), onSuccess: () => { toast("已定稿"); refresh(); } });
  const remove = useMutation({ mutationFn: () => call("", "DELETE"), onSuccess: () => { toast("已删除"); client.invalidateQueries({ queryKey: ["outputs"] }); navigate("/app/outputs"); } });

  if (error) return <Page><p className="text-muted">{(error as Error).message || "没有这篇草稿"} · <Link to="/app/outputs" className="text-accent-ink">回到列表</Link></p></Page>;
  if (isLoading || !o) return <Page><Skeleton className="h-8 w-2/3" /><Skeleton className="mt-4 h-64 w-full" /></Page>;
  const numberToItem = new Map(o.citations.map((c) => [c.n, c.item_id]));
  const copy = async () => {
    const lines = [o.title, "", o.body];
    if (o.citations.length) { lines.push("", "素材出处："); for (const c of o.citations) lines.push(`[${c.n}] 《${c.title}》 ${platformName(c.platform)} ${c.url || ""}`.trim()); }
    try { await navigator.clipboard.writeText(lines.join("\n")); toast("已复制正文和出处"); } catch { toast("复制失败，请手动选择文字"); }
  };

  return (
    <Page>
      <div className="flex flex-wrap items-center gap-2 text-[13px] text-muted">
        <Badge tone="accent">{o.kind_name} · {o.form}</Badge><Badge tone={STATUS[o.status]?.tone}>{STATUS[o.status]?.text}</Badge>
        {o.topic && <Link to={`/app/topics/${o.topic.id}`}><Badge>{o.topic.name}</Badge></Link>}
        <span>{when(o.updated_at)}</span>
        <Link to="/app/outputs" className="ml-auto text-accent-ink">全部草稿 <ArrowRight className="inline size-3.5" /></Link>
      </div>
      <h1 className="mt-3 text-[24px] font-semibold leading-snug tracking-tight">{o.title || (o.status === "generating" ? "正在生成…" : "没有生成成功")}</h1>
      {o.request && <p className="mt-1 text-[13.5px] text-muted">要求：{o.request}</p>}

      {o.status === "generating" && (
        <div className="mt-6 flex items-center gap-3 rounded-xl bg-sidebar px-4 py-4 text-[14px] text-muted">
          <LoaderCircle className="size-4 animate-spin text-accent" /> 正在从你的收藏里找素材、写草稿，通常要一到两分钟。可以先离开，回来再看。
        </div>
      )}
      {o.status === "failed" && (
        <div className="mt-6 space-y-3">
          <p className="rounded-xl bg-[#FBE9E7] px-4 py-3 text-[14px] text-bad">{o.error || "生成失败"}</p>
          <div className="flex gap-2"><Button size="sm" disabled={revise.isPending} onClick={() => revise.mutate()}>重试</Button>
            <Button size="sm" variant="outline" onClick={() => setConfirmDelete(true)}><Trash2 /> 删除</Button></div>
        </div>
      )}
      {(o.status === "draft" || o.status === "final") && (
        <>
          <div className="mt-4 flex flex-wrap gap-2">
            {o.status !== "final" && <Button size="sm" disabled={finalize.isPending} onClick={() => finalize.mutate()}><Check /> 定稿</Button>}
            <Button size="sm" variant="outline" onClick={copy}><Copy /> 复制</Button>
            <Button size="sm" variant="outline" onClick={() => { setTitle(o.title); setBody(o.body); setEditing(true); }}><Pencil /> 编辑</Button>
            <Button size="sm" variant="ghost" onClick={() => setConfirmDelete(true)}><Trash2 /> 删除</Button>
          </div>
          {editing ? (
            <form className="mt-5 space-y-3" onSubmit={(e) => { e.preventDefault(); save.mutate(); }}>
              <Input value={title} onChange={(e) => setTitle(e.target.value)} maxLength={200} aria-label="标题" />
              <textarea value={body} onChange={(e) => setBody(e.target.value)} rows={20} aria-label="正文"
                className="w-full rounded-[10px] border border-line-strong bg-panel px-3 py-2 font-mono text-[13.5px] leading-relaxed outline-none focus:border-accent/60" />
              <div className="flex gap-2"><Button size="sm" type="submit" disabled={save.isPending}>保存</Button><Button size="sm" variant="outline" type="button" onClick={() => setEditing(false)}>取消</Button></div>
            </form>
          ) : (
            <article className="mt-6 rounded-[var(--radius-card)] border border-line bg-panel px-6 py-5">
              <CitedMarkdown text={o.body} numberToItem={numberToItem} />
              <h2 className="mb-2 mt-6 text-[13px] font-medium text-faint">素材出处</h2>
              {o.citations.length ? (
                <ol className="space-y-1.5">{o.citations.map((c) => (
                  <li key={c.n} className="flex flex-wrap items-baseline gap-2 text-[14px]">
                    <span className="w-6 text-right font-mono text-xs text-faint">{c.n}</span>
                    <button type="button" onClick={() => openItem(c.item_id)} className="text-left text-ink hover:text-accent-ink">《{c.title}》</button>
                    <PlatformMark platform={c.platform} />
                    {c.coarse && <Badge tone="outline">未精读</Badge>}{c.outdated && <Badge tone="warn">可能已过时</Badge>}
                  </li>
                ))}</ol>
              ) : <p className="text-[14px] text-muted">这份草稿没有引用到你的收藏。</p>}
            </article>
          )}
          <form className="mt-6 space-y-2" onSubmit={(e) => { e.preventDefault(); revise.mutate(); }}>
            <h2 className="text-[13px] font-medium text-faint">按意见修改</h2>
            <textarea value={feedback} onChange={(e) => setFeedback(e.target.value)} rows={2} maxLength={1000}
              placeholder="写下修改意见，比如：开头更抓人一些，第二部分多举例子"
              className="w-full rounded-[10px] border border-line-strong bg-panel px-3 py-2 text-[14.5px] outline-none focus:border-accent/60" />
            <div className="flex items-center gap-3"><Button size="sm" type="submit" disabled={revise.isPending}>修改</Button>
              <span className="text-[12.5px] text-faint">素材和编号不变；不写意见就换一种写法重写。</span></div>
          </form>
        </>
      )}
      <Confirm open={confirmDelete} onOpenChange={setConfirmDelete} title="删除这份草稿？" body="删除后不能恢复。" confirmText="删除" danger onConfirm={() => remove.mutate()} />
    </Page>
  );
}
