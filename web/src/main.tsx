import { StrictMode, useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import { BrowserRouter } from "react-router";
import { MutationCache, QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { Toaster, toast } from "sonner";
import { TooltipProvider } from "@/components/ui/tooltip";
import { App } from "@/App";
import { ApiError, api } from "@/lib/api";
import "./index.css";

const client = new QueryClient({
  // A failed action always says so, unless the page handles the error itself.
  mutationCache: new MutationCache({
    onError: (err, _vars, _ctx, mutation) => {
      if (!mutation.options.onError) toast((err as Error).message || "操作失败，请稍后再试");
    },
  }),
  defaultOptions: {
    queries: {
      retry: (count, err) => !(err instanceof ApiError && err.status < 500) && count < 2,
      refetchOnWindowFocus: false,
    },
  },
});

/** /brain is the stable entry (home-screen icon, notifications, pairing links); old #/… addresses map to the new pages. */
function legacyTarget(): string | null {
  const { pathname, hash } = location;
  const atBrain = pathname.replace(/\/$/, "") === "/brain";
  if (!hash.startsWith("#/")) return atBrain ? `/app/chat${hash.startsWith("#pair=") ? hash : ""}` : null;
  const [path, qs] = hash.slice(1).split("?");
  const [page, id] = path.split("/").filter(Boolean);
  const n = id && /^\d+$/.test(id) ? id : "";
  const q = new URLSearchParams(qs || "").get("q");
  const pages: Record<string, string> = {
    item: n ? `/app/library?item=${n}` : "/app/library", topic: n ? `/app/topics/${n}` : "/app/graph", map: "/app/graph",
    digest: n ? `/app/digests/${n}` : "/app/digests", digests: "/app/digests", actions: "/app/actions",
    output: n ? `/app/outputs/${n}` : "/app/outputs", outputs: "/app/outputs", settings: "/app/settings", sources: "/app/sources",
    ask: q ? `/app/chat?q=${encodeURIComponent(q)}` : "/app/chat",
  };
  return pages[page] || "/app/chat";
}
const legacy = legacyTarget();
if (legacy) history.replaceState(null, "", legacy);
// Keeps Recall installable on the home screen and its notifications current.
if ("serviceWorker" in navigator) navigator.serviceWorker.register("/brain-sw.js", { scope: "/" }).catch(() => {});

/** A pairing link (#pair=…) pairs this browser; otherwise renew the 30-day session, then check access. */
function Gate({ children }: { children: React.ReactNode }) {
  const [state, setState] = useState<"checking" | "ok" | "not-paired">("checking");
  useEffect(() => {
    (async () => {
      const pair = location.hash.match(/^#pair=([\w.-]+)$/);
      if (pair) {
        history.replaceState(null, "", location.pathname + location.search);
        try { await api("/pair", { method: "POST", body: { code: pair[1] } }); toast("配对成功"); }
        catch (err) { toast((err as Error).message); }
      } else {
        await fetch("/api/session", { method: "POST", credentials: "same-origin" }).catch(() => {});
      }
      try { await api("/me"); setState("ok"); }
      catch (err) { setState(err instanceof ApiError && err.notPaired ? "not-paired" : "ok"); }
    })();
  }, []);
  if (state === "checking") return null;
  if (state === "not-paired") {
    return (
      <div className="grid h-full place-items-center px-6">
        <div className="max-w-sm text-center">
          <span className="mx-auto grid size-12 place-items-center rounded-2xl bg-ink text-lg font-semibold text-white">R</span>
          <h1 className="mt-5 text-xl font-semibold">这台设备还没有配对</h1>
          <p className="mt-3 text-[14px] leading-relaxed text-muted">
            在运行 Recall 的电脑上执行 <code className="rounded bg-black/[0.05] px-1">python scripts/recall_pair.py</code>，
            用生成的链接打开；或在已配对的设备上「设置 → 配对其他设备」生成链接。
          </p>
        </div>
      </div>
    );
  }
  return <>{children}</>;
}

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <QueryClientProvider client={client}>
      <TooltipProvider>
        <BrowserRouter>
          <Gate><App /></Gate>
        </BrowserRouter>
        <Toaster position="top-center" toastOptions={{ className: "!rounded-xl !text-[14px]" }} />
      </TooltipProvider>
    </QueryClientProvider>
  </StrictMode>,
);
