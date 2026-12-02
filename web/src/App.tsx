import { lazy } from "react";
import { Navigate, Route, Routes } from "react-router";
import { AppShell } from "@/components/AppShell";
import { ChatIndex, ChatPage } from "@/pages/ChatPage";
import { LibraryPage } from "@/pages/LibraryPage";

// Chat and the library load with the app; the other pages (graph, charts…) load when first opened.
// A page that fails to load is either a network blip or an old build whose files were pruned. Only
// the latter is fixed by reloading: ask for the current page and compare its entry file with ours.
// Otherwise the error reaches PageError, which offers a retry.
const ENTRY = /\/static\/app\/assets\/index-[\w-]+\.js/;
const loadedEntry = () =>
  Array.from(document.querySelectorAll<HTMLScriptElement>("script[type=module][src]")).map((s) => s.src.match(ENTRY)?.[0]).find(Boolean);

async function buildChanged(): Promise<boolean> {
  try {
    const res = await fetch("/app", { cache: "no-store", credentials: "same-origin" });
    if (!res.ok) return false;
    const current = (await res.text()).match(ENTRY)?.[0];
    const mine = loadedEntry();
    return Boolean(current && mine && current !== mine);
  } catch {
    return false;  // offline: reloading would not help
  }
}

const page = <K extends string>(load: () => Promise<Record<K, React.ComponentType>>, name: K) =>
  lazy(() => load().then((m) => ({ default: m[name] }), async (err) => {
    const last = Number(sessionStorage.getItem("recall.reloadedAt") || 0);
    if (Date.now() - last > 30_000 && await buildChanged()) {
      sessionStorage.setItem("recall.reloadedAt", String(Date.now()));
      location.reload();
      return new Promise<never>(() => {});  // keep the loading state until the page goes away
    }
    throw err;
  }));
const GraphPage = page(() => import("@/pages/GraphPage"), "GraphPage");
const TopicPage = page(() => import("@/pages/TopicPage"), "TopicPage");
const TrailsPage = page(() => import("@/pages/TrailsPage"), "TrailsPage");
const TrailPage = page(() => import("@/pages/TrailsPage"), "TrailPage");
const InsightsPage = page(() => import("@/pages/InsightsPage"), "InsightsPage");
const DigestsPage = page(() => import("@/pages/DigestsPage"), "DigestsPage");
const DigestPage = page(() => import("@/pages/DigestsPage"), "DigestPage");
const ActionsPage = page(() => import("@/pages/ActionsPage"), "ActionsPage");
const OutputsPage = page(() => import("@/pages/OutputsPage"), "OutputsPage");
const OutputPage = page(() => import("@/pages/OutputsPage"), "OutputPage");
const SettingsPage = page(() => import("@/pages/SettingsPage"), "SettingsPage");
const SourcesPage = page(() => import("@/pages/SourcesPage"), "SourcesPage");
const MorePage = page(() => import("@/pages/MorePage"), "MorePage");

export function App() {
  return (
    <Routes>
      <Route path="/app" element={<AppShell />}>
        <Route index element={<Navigate to="/app/chat" replace />} />
        <Route path="chat" element={<ChatIndex />} />
        <Route path="chat/:chatId" element={<ChatPage />} />
        <Route path="library" element={<LibraryPage />} />
        <Route path="graph" element={<GraphPage />} />
        <Route path="topics/:topicId" element={<TopicPage />} />
        <Route path="trails" element={<TrailsPage />} />
        <Route path="trails/:topicId" element={<TrailPage />} />
        <Route path="insights" element={<InsightsPage />} />
        <Route path="digests" element={<DigestsPage />} />
        <Route path="digests/:digestId" element={<DigestPage />} />
        <Route path="actions" element={<ActionsPage />} />
        <Route path="outputs" element={<OutputsPage />} />
        <Route path="outputs/:outputId" element={<OutputPage />} />
        <Route path="settings" element={<SettingsPage />} />
        <Route path="sources" element={<SourcesPage />} />
        <Route path="more" element={<MorePage />} />
        <Route path="*" element={<Navigate to="/app/chat" replace />} />
      </Route>
      <Route path="*" element={<Navigate to="/app/chat" replace />} />
    </Routes>
  );
}
