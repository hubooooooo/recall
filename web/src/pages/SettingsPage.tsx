import { useState } from "react";
import { Link } from "react-router";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { Bell, Download, KeyRound, Link2 } from "lucide-react";
import { Confirm } from "@/components/Confirm";
import { Page, PageHeader } from "@/components/PageHeader";
import { Button, buttonVariants } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { api, type Device, type PushSettings } from "@/lib/api";
import { cn, when } from "@/lib/utils";

const WEEKDAY = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"];
type PushDevice = { device_name: string; service: string; created_at: string };

function urlB64ToUint8(base64: string) {
  const pad = "=".repeat((4 - (base64.length % 4)) % 4);
  const raw = atob((base64 + pad).replace(/-/g, "+").replace(/_/g, "/"));
  return Uint8Array.from(raw, (c) => c.charCodeAt(0));
}

async function enablePush(): Promise<PushDevice[]> {
  const standalone = matchMedia("(display-mode: standalone)").matches || (navigator as Navigator & { standalone?: boolean }).standalone;
  if (!("serviceWorker" in navigator) || !("PushManager" in window)) {
    throw new Error(/iPhone|iPad/.test(navigator.userAgent) && !standalone ? "请先「分享 → 添加到主屏幕」，再从主屏幕打开 Recall 开启通知" : "这个浏览器不支持网页通知");
  }
  if ((await Notification.requestPermission()) !== "granted") throw new Error("没有获得通知权限，可以在系统设置里打开");
  await navigator.serviceWorker.register("/brain-sw.js", { scope: "/" });
  const reg = await navigator.serviceWorker.ready;
  const { public_key } = await api<{ public_key: string }>("/push/key");
  const sub = await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: urlB64ToUint8(public_key) });
  const json = sub.toJSON();
  const ua = navigator.userAgent;
  const device = /iPhone/.test(ua) ? "iPhone" : /iPad/.test(ua) ? "iPad" : /Mac/.test(ua) ? "Mac" : "设备";
  const data = await api<{ devices: PushDevice[] }>("/push/subscribe", { method: "POST", body: { endpoint: json.endpoint, keys: json.keys, device_name: device } });
  return data.devices;
}

const select = "h-9 rounded-[10px] border border-line-strong bg-panel px-2 text-[14px] outline-none";

export function SettingsPage() {
  const client = useQueryClient();
  const push = useQuery({ queryKey: ["push-devices"], queryFn: () => api<{ devices: PushDevice[] }>("/push/devices") });
  const schedule = useQuery({ queryKey: ["push-settings"], queryFn: () => api<PushSettings>("/settings/push") });
  const devices = useQuery({ queryKey: ["devices"], queryFn: () => api<Device[]>("/devices") });
  const topics = useQuery({ queryKey: ["categories"], queryFn: () => api<{ categories: { code: string; name: string }[] }>("/topics") });
  const [pairUrl, setPairUrl] = useState("");
  const [token, setToken] = useState("");
  const [deviceName, setDeviceName] = useState("iPhone");
  const [revoke, setRevoke] = useState<Device | null>(null);

  const enable = useMutation({ mutationFn: enablePush, onSuccess: () => { toast("通知已开启"); push.refetch(); }, onError: (e) => toast((e as Error).message || "开启失败") });
  const test = useMutation({
    mutationFn: () => api<{ delivered: number; error?: string }>("/push/test", { method: "POST" }),
    onSuccess: (r) => toast(r.delivered ? `已发送到 ${r.delivered} 台设备` : `没有送达：${r.error || "还没有开启通知的设备"}`),
  });
  const saveSchedule = useMutation({
    mutationFn: (changes: Record<string, unknown>) => api<PushSettings>("/settings/push", { method: "PATCH", body: changes }),
    onSuccess: (s) => { client.setQueryData(["push-settings"], s); toast("已保存"); },
    onError: (e) => toast((e as Error).message),
  });
  const pair = useMutation({ mutationFn: () => api<{ url: string }>("/pair-link", { method: "POST" }), onSuccess: (d) => setPairUrl(d.url) });
  const [confirmSignOut, setConfirmSignOut] = useState(false);
  const signOutOthers = useMutation({
    mutationFn: () => api("/sessions/sign-out-others", { method: "POST" }),
    onSuccess: () => toast("其他设备都已退出，这台设备保持登录"),
    onError: (e) => toast((e as Error).message),
  });
  const newToken = useMutation({
    mutationFn: () => api<{ token: string }>("/devices", { method: "POST", body: { device_name: deviceName.trim() || "iPhone" } }),
    onSuccess: (d) => { setToken(d.token); devices.refetch(); },
  });
  const revokeToken = useMutation({ mutationFn: (id: number) => api(`/devices/${id}`, { method: "DELETE" }), onSuccess: () => devices.refetch() });
  const s = schedule.data;
  const hours = (value: number, onChange: (h: number) => void) => (
    <select className={select} value={value} onChange={(e) => onChange(Number(e.target.value))}>
      {Array.from({ length: 24 }, (_, n) => <option key={n} value={n}>{String(n).padStart(2, "0")}:00</option>)}
    </select>
  );

  return (
    <Page>
      <PageHeader title="设置" subtitle={<><Link to="/app/sources" className="text-accent-ink">采集状态 →</Link></>} />

      <Section icon={<Bell />} title="通知" note="采集出问题、日报周报和行动提醒会推送到开启了通知的设备。iPhone 要从主屏幕打开 Recall 才能开启。">
        <div className="flex flex-wrap gap-2">
          <Button size="sm" disabled={enable.isPending} onClick={() => enable.mutate()}>在这台设备上开启通知</Button>
          <Button size="sm" variant="outline" disabled={test.isPending} onClick={() => test.mutate()}>发测试通知</Button>
        </div>
        <ul className="mt-3 space-y-1 text-[13.5px] text-ink-2">
          {push.data?.devices.length === 0 && <li className="text-muted">还没有开启通知的设备。</li>}
          {push.data?.devices.map((d, i) => <li key={i}>{d.device_name}<span className="text-faint"> · {d.service} · 开启于{when(d.created_at)}</span></li>)}
        </ul>
        {s && (
          <div className="mt-4 space-y-3 border-t border-line pt-4 text-[14px]">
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
            <p className="text-[12.5px] text-faint">时间按运行 Recall 的那台 Mac 的时区。没有内容时不推。</p>
          </div>
        )}
      </Section>

      <Section title="四个大类" note="精读过的收藏会被归到这四个大类之一，下面再自动分出主题。改名后，之后的整理会用新名字。">
        <div className="space-y-2">
          {topics.data?.categories.map((c) => <CategoryRow key={c.code} code={c.code} name={c.name} />)}
        </div>
      </Section>

      <Section icon={<Link2 />} title="配对其他设备" note="生成一个 10 分钟有效的链接，在另一台设备上打开，它就能看到同一个第二大脑。那台设备要开着 Tailscale。">
        <Button size="sm" disabled={pair.isPending} onClick={() => pair.mutate()}>生成配对链接</Button>
        {pairUrl && <><code className="mt-3 block break-all rounded-lg bg-sidebar px-3 py-2 text-[12.5px]">{pairUrl}</code>
          <p className="mt-1 text-[12.5px] text-faint">可以用隔空投送发到 iPhone。链接 10 分钟后失效，只能用一次，不要发给别人。</p></>}
        <div className="mt-4 border-t border-line pt-4">
          <Button size="sm" variant="outline" disabled={signOutOthers.isPending} onClick={() => setConfirmSignOut(true)}>退出其他所有设备</Button>
          <p className="mt-1 text-[12.5px] text-faint">手机丢了或在别人电脑上打开过时用。这台设备保持登录，其他设备要重新配对；快捷指令不受影响。</p>
        </div>
        <Confirm open={confirmSignOut} onOpenChange={setConfirmSignOut} title="退出其他所有设备？"
          body="除了这台设备，所有已配对的浏览器和主屏幕 App 都会退出，要用配对链接重新配对。快捷指令和设备令牌不受影响。"
          confirmText="全部退出" danger onConfirm={() => signOutOthers.mutate()} />
      </Section>

      <Section icon={<Download />} title="iPhone 快捷指令" note="在 iPhone 上点下面的按钮，下载后点「添加快捷指令」。以后在 B 站、抖音、小宇宙等 App 里点「分享 → 存到 Recall」就行。不需要令牌，开着 Tailscale 即可。">
        <a className={buttonVariants({ size: "sm" })} href="/api/brain/shortcut">安装「存到 Recall」</a>
      </Section>

      <Section icon={<KeyRound />} title="设备令牌（可选）" note="只有不经过 Tailscale 发送时才需要。令牌只显示一次，丢了就撤销后重新生成。">
        <div className="flex flex-wrap gap-2">
          <Input value={deviceName} onChange={(e) => setDeviceName(e.target.value)} className="h-9 max-w-52" aria-label="设备名称" />
          <Button size="sm" className="h-9" disabled={newToken.isPending} onClick={() => newToken.mutate()}>生成令牌</Button>
        </div>
        {token && <><p className="mt-3 text-[13px]">新令牌（现在复制，之后不会再显示）：</p>
          <code className="mt-1 block break-all rounded-lg bg-sidebar px-3 py-2 text-[12.5px]">{token}</code>
          <p className="mt-1 text-[12.5px] text-faint">收件地址：{location.origin}/api/brain/inbox</p></>}
        <ul className="mt-3 divide-y divide-line">
          {devices.data?.length === 0 && <li className="py-2 text-[13.5px] text-muted">还没有设备令牌。</li>}
          {devices.data?.map((d) => (
            <li key={d.id} className="flex items-center justify-between py-2 text-[14px]">
              <span>{d.device_name}<span className="text-faint"> · 创建于{when(d.created_at)}{d.last_used_at ? ` · 最近使用${when(d.last_used_at)}` : ""}</span></span>
              <Button size="sm" variant="ghost" className="text-bad" onClick={() => setRevoke(d)}>撤销</Button>
            </li>
          ))}
        </ul>
      </Section>
      <Confirm open={!!revoke} onOpenChange={(o) => !o && setRevoke(null)} title={`撤销「${revoke?.device_name}」的令牌？`}
        body="撤销后，它将不能再发送链接。" confirmText="撤销" danger onConfirm={() => revoke && revokeToken.mutate(revoke.id)} />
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

function Section({ title, note, icon, children }: { title: string; note?: string; icon?: React.ReactNode; children: React.ReactNode }) {
  return (
    <section className="mt-6 rounded-[var(--radius-card)] border border-line bg-panel p-5">
      <h2 className="flex items-center gap-2 text-[16px] font-semibold [&_svg]:size-4 [&_svg]:text-muted">{icon}{title}</h2>
      {note && <p className="mb-3 mt-1 text-[13px] leading-relaxed text-muted">{note}</p>}
      {children}
    </section>
  );
}
