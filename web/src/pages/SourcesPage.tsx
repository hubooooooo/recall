import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router";
import { toast } from "sonner";
import { Page, PageHeader } from "@/components/PageHeader";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { api, type Notice, type Source } from "@/lib/api";

const STATUS: Record<string, { text: string; tone: "good" | "muted" | "warn" | "bad" }> = {
  ok: { text: "正常", tone: "good" }, new: { text: "还没运行", tone: "muted" }, needs_login: { text: "需要登录", tone: "warn" },
  failing: { text: "出错", tone: "bad" }, backoff: { text: "被限流，已放慢", tone: "warn" },
};
const ERROR_KIND: Record<string, string> = { auth_expired: "登录过期", rate_limited: "被限流", schema_changed: "平台页面变了",
  network: "网络问题", unknown: "未知错误", busy: "浏览器忙" };

function at(iso: string | null) {
  if (!iso) return "—";
  const d = new Date(iso);
  return `${d.getMonth() + 1}/${d.getDate()} ${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}`;
}

export function SourcesPage() {
  const sources = useQuery({ queryKey: ["sources"], queryFn: () => api<{ sources: Source[] }>("/sources"), refetchInterval: 20_000 });
  const notes = useQuery({ queryKey: ["notifications"], queryFn: () => api<Notice[]>("/notifications?limit=15") });
  return (
    <Page>
      <PageHeader title="采集状态" subtitle={<>照常在平台上收藏，每 1–2 小时自动同步 · <Link to="/app/settings" className="text-accent-ink">通知设置</Link></>} />
      <div className="mt-6 space-y-3">
        {sources.isLoading && <Skeleton className="h-32 w-full" />}
        {sources.data?.sources.map((s) => <SourceCard key={s.id} src={s} />)}
      </div>
      <h2 className="mb-2 mt-8 text-[13px] font-medium text-faint">最近的通知</h2>
      <ul className="divide-y divide-line rounded-[var(--radius-card)] border border-line bg-panel">
        {notes.data?.length === 0 && <li className="p-4 text-[14px] text-muted">还没有通知。</li>}
        {notes.data?.map((n) => (
          <li key={n.id} className="p-4">
            <div className="flex items-baseline justify-between gap-3"><strong className="text-[14.5px] font-medium">{n.title}</strong><span className="shrink-0 text-[12.5px] text-faint">{at(n.created_at)}</span></div>
            {n.body && <p className="mt-1 text-[13.5px] leading-relaxed text-ink-2">{n.body}</p>}
            <p className="mt-1 text-[12.5px] text-faint">{n.delivered ? `已送达 ${n.delivered} 台设备` : `没有送达${n.error ? `：${n.error}` : "（还没有开启通知的设备）"}`}</p>
          </li>
        ))}
      </ul>
    </Page>
  );
}

function SourceCard({ src }: { src: Source }) {
  const client = useQueryClient();
  const reload = () => client.invalidateQueries({ queryKey: ["sources"] });
  const patch = useMutation({ mutationFn: (body: unknown) => api(`/sources/${src.id}`, { method: "PATCH", body }), onSuccess: reload });
  const sync = useMutation({ mutationFn: () => api(`/sources/${src.id}/sync`, { method: "POST" }), onSuccess: () => { toast("已开始同步，稍后自动刷新"); setTimeout(reload, 8000); } });
  const importAct = useMutation({ mutationFn: (action: "start" | "pause") => api(`/sources/${src.id}/import`, { method: "POST", body: { action } }),
    onSuccess: reload, onError: (e) => toast((e as Error).message) });
  const status = STATUS[src.status] || { text: src.status, tone: "muted" as const };
  const last = src.runs?.[0];
  const folders = Object.entries(src.config?.folders || {});
  const d = src.depth || {};
  const waiting = (d.coarse || 0) + (d.reading || 0);
  const importState: Record<string, [string, string | null, "start" | "pause" | null]> = {
    "": ["还没有导入旧收藏。导入后先只存标题和简介（马上能搜到），再每天精读一批。", "导入旧收藏", "start"],
    running: [`正在导入旧收藏：已导入 ${src.imported} 条，分批进行。`, "暂停导入", "pause"],
    paused: [`导入已暂停：已导入 ${src.imported} 条。`, "继续导入", "start"],
    done: [`旧收藏已全部导入：共 ${src.imported} 条。`, null, null],
  };
  const [importText, importButton, importAction] = importState[src.import_status || ""] || ["", null, null];
  return (
    <section className="rounded-[var(--radius-card)] border border-line bg-panel p-5">
      <div className="flex flex-wrap items-center gap-2">
        <h2 className="text-[16px] font-semibold">{src.name}</h2>
        {src.enabled ? <Badge tone={status.tone}>{status.text}</Badge> : <Badge>已暂停</Badge>}
      </div>
      <p className="mt-1.5 flex flex-wrap gap-x-4 text-[13px] text-muted">
        <span>上次成功：{at(src.last_ok_at)}</span>
        {!!src.enabled && <span>下次同步：{src.next_run_at ? at(src.next_run_at) : "马上"}</span>}
        {!!last?.ok && <span>上次看了 {last.found} 条，新增 {last.new} 条</span>}
      </p>
      {src.status === "needs_login" && (
        <div className="mt-3 rounded-lg bg-[#FBF0E1] px-3 py-2 text-[13.5px] text-warn">
          {src.ever_ok ? "登录过期了。" : "还没有登录这个平台。"}{src.login_text || "在 Mac 的终端里运行："}
          {src.login_command && <code className="mt-1 block rounded bg-white/70 px-2 py-1 text-[12.5px] text-ink">{src.login_command}</code>}
        </div>
      )}
      {src.last_error && src.status !== "needs_login" && (
        <p className="mt-3 rounded-lg bg-[#FBE9E7] px-3 py-2 text-[13.5px] text-bad">{ERROR_KIND[src.fail_kind] || "出错"}：{src.last_error}</p>
      )}
      {src.diagnosis && (
        <div className="mt-3 rounded-lg bg-sidebar px-3 py-2 text-[13.5px] leading-relaxed">
          <div className="text-[12px] text-faint">诊断（Claude 的分析，仅供参考，不会自动改代码）</div>
          <p className="mt-1">{src.diagnosis.cause_zh}</p>
          {!!src.diagnosis.options?.length && (
            <ol className="mt-2 list-decimal space-y-1.5 pl-5">
              {src.diagnosis.options.map((o, i) => (
                <li key={i}>{o.plan_zh}
                  {(o.pros_zh || o.cons_zh) && <div className="text-[12.5px] text-muted">{[o.pros_zh && `好处：${o.pros_zh}`, o.cons_zh && `代价：${o.cons_zh}`].filter(Boolean).join("；")}</div>}
                </li>
              ))}
            </ol>
          )}
          {src.diagnosis.owner_action_zh && <p className="mt-2"><strong className="font-medium">你需要做的：</strong>{src.diagnosis.owner_action_zh}</p>}
          {!!src.diagnosis.code_changes?.length && (
            <ul className="mt-2 space-y-1 text-[12.5px] text-muted">
              {src.diagnosis.code_changes.map((c, i) => <li key={i}><code className="rounded bg-white/70 px-1 text-ink-2">{c.file}</code>：{c.change_zh}</li>)}
            </ul>
          )}
        </div>
      )}
      {folders.length > 0 && (
        <details className="mt-3">
          <summary className="cursor-pointer text-[13.5px] text-muted">收藏夹（{folders.length} 个）</summary>
          <div className="mt-2 space-y-1">
            {folders.map(([fid, f]) => (
              <label key={fid} className="flex items-center gap-2 text-[14px]">
                <input type="checkbox" checked={f.enabled !== false}
                  onChange={(e) => patch.mutate({ folders: { [fid]: e.target.checked } }, { onSuccess: () => toast(e.target.checked ? `会同步「${f.title}」` : `不再同步「${f.title}」`) })} />
                {f.title}<span className="text-faint">{f.count ?? ""} 条</span>
              </label>
            ))}
          </div>
        </details>
      )}
      {src.can_import && (
        <div className="mt-3 rounded-lg border border-line px-3 py-2.5 text-[13.5px]">
          <p>{importText}</p>
          {(waiting > 0 || (d.deep || 0) > 0) && (
            <p className="mt-0.5 text-muted">已精读 {d.deep || 0} 条，未精读 {waiting} 条{waiting ? `，按每天 ${src.deep_per_day} 条约 ${src.days_left} 天读完` : ""}</p>
          )}
          {importButton && importAction && <Button size="sm" variant={importAction === "pause" ? "outline" : "default"} className="mt-2" onClick={() => importAct.mutate(importAction)}>{importButton}</Button>}
        </div>
      )}
      <div className="mt-3 flex gap-2">
        {!!src.enabled && <Button size="sm" disabled={sync.isPending} onClick={() => sync.mutate()}>立即同步</Button>}
        <Button size="sm" variant="outline" onClick={() => patch.mutate({ enabled: !src.enabled })}>{src.enabled ? "暂停" : "启用"}</Button>
      </div>
    </section>
  );
}
