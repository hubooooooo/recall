import { useState } from "react";
import { Link } from "react-router";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { Page, PageHeader } from "@/components/PageHeader";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { api, type PushSettings } from "@/lib/api";
import { cn } from "@/lib/utils";

const WEEKDAY = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"];
const select = "h-9 rounded-[10px] border border-line-strong bg-panel px-2 text-[14px] outline-none";

export function SettingsPage() {
  const client = useQueryClient();
  const schedule = useQuery({ queryKey: ["push-settings"], queryFn: () => api<PushSettings>("/settings/push") });
  const topics = useQuery({ queryKey: ["categories"], queryFn: () => api<{ categories: { code: string; name: string }[] }>("/topics") });

  const saveSchedule = useMutation({
    mutationFn: (changes: Record<string, unknown>) => api<PushSettings>("/settings/push", { method: "PATCH", body: changes }),
    onSuccess: (s) => { client.setQueryData(["push-settings"], s); toast("已保存"); },
    onError: (e) => toast((e as Error).message),
  });
  const s = schedule.data;
  const hours = (value: number, onChange: (h: number) => void) => (
    <select className={select} value={value} onChange={(e) => onChange(Number(e.target.value))}>
      {Array.from({ length: 24 }, (_, n) => <option key={n} value={n}>{String(n).padStart(2, "0")}:00</option>)}
    </select>
  );

  return (
    <Page>
      <PageHeader title="设置" subtitle={<><Link to="/app/sources" className="text-accent-ink">采集状态 →</Link></>} />

      <Section title="日报、周报和行动提醒" note="到点自动整理好，在「日报和周报」和「行动」里看。到点时 Recall 没开着，下次打开会补上。">
        {s && (
          <div className="space-y-3 text-[14px]">
            <label className="flex flex-wrap items-center gap-2">
              <input type="checkbox" checked={s.daily.enabled} onChange={(e) => saveSchedule.mutate({ daily: { enabled: e.target.checked } })} />
              新关联日报：每天 {hours(s.daily.hour, (h) => saveSchedule.mutate({ daily: { hour: h } }))}
            </label>
            <label className="flex flex-wrap items-center gap-2">
              <input type="checkbox" checked={s.weekly.enabled} onChange={(e) => saveSchedule.mutate({ weekly: { enabled: e.target.checked } })} />
              每周总结：
              <select className={select} value={s.weekly.weekday} onChange={(e) => saveSchedule.mutate({ weekly: { weekday: Number(e.target.value) } })}>
                {WEEKDAY.map((d, n) => <option key={n} value={n}>{d}</option>)}
              </select>
              {hours(s.weekly.hour, (h) => saveSchedule.mutate({ weekly: { hour: h } }))}
            </label>
            <div className="flex flex-wrap items-center gap-2">
              <input type="checkbox" checked={s.actions.enabled} onChange={(e) => saveSchedule.mutate({ actions: { enabled: e.target.checked } })} aria-label="行动提醒" />
              行动提醒：
              {WEEKDAY.map((d, n) => {
                const on = s.actions.weekdays.includes(n);
                return (
                  <button key={n} type="button" onClick={() => {
                    // From the cache, not this render: two quick clicks must both count.
                    const current = client.getQueryData<PushSettings>(["push-settings"]) ?? s;
                    const days = new Set(current.actions.weekdays); if (days.has(n)) days.delete(n); else days.add(n);
                    const weekdays = [...days].sort();
                    client.setQueryData<PushSettings>(["push-settings"], { ...current, actions: { ...current.actions, weekdays } });
                    saveSchedule.mutate({ actions: { weekdays } });
                  }} className={cn("h-7 rounded-full border border-line px-2.5 text-[12.5px]", on ? "border-ink bg-ink text-white" : "text-muted")}>{d}</button>
                );
              })}
              {hours(s.actions.hour, (h) => saveSchedule.mutate({ actions: { hour: h } }))}
            </div>
          </div>
        )}
      </Section>

      <Section title="四个大类" note="精读过的收藏会被归到这四个大类之一，下面再自动分出主题。改名后，之后的整理会用新名字。">
        <div className="space-y-2">
          {topics.data?.categories.map((c) => <CategoryRow key={c.code} code={c.code} name={c.name} />)}
        </div>
      </Section>
    </Page>
  );
}

function CategoryRow({ code, name }: { code: string; name: string }) {
  const client = useQueryClient();
  const [value, setValue] = useState(name);
  const save = useMutation({ mutationFn: () => api(`/categories/${code}`, { method: "PATCH", body: { name: value.trim() } }),
    onSuccess: () => {
      toast("已保存");
      for (const key of [["categories"], ["map-graph"], ["map"], ["insights"], ["topic"]]) client.invalidateQueries({ queryKey: key });
    },
    onError: (e) => toast((e as Error).message) });
  return (
    <form className="flex gap-2" onSubmit={(e) => { e.preventDefault(); save.mutate(); }}>
      <Input value={value} onChange={(e) => setValue(e.target.value)} maxLength={64} className="h-9" aria-label={`大类名称：${name}`} />
      <Button size="sm" variant="outline" className="h-9" type="submit" disabled={value.trim() === name || !value.trim() || save.isPending}>保存</Button>
    </form>
  );
}

function Section({ title, note, children }: { title: string; note?: string; children: React.ReactNode }) {
  return (
    <section className="mt-6 rounded-[var(--radius-card)] border border-line bg-panel p-5">
      <h2 className="text-[16px] font-semibold">{title}</h2>
      {note && <p className="mb-3 mt-1 text-[13px] leading-relaxed text-muted">{note}</p>}
      {children}
    </section>
  );
}
