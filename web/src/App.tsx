import { lazy } from "react";
import { Navigate, Route, Routes } from "react-router";
import { AppShell } from "@/components/AppShell";
import { ChatIndex, ChatPage } from "@/pages/ChatPage";
import { LibraryPage } from "@/pages/LibraryPage";

// Chat and the library load with the app; the other pages (graph, charts…) load when first opened.
// After a new build the old page's files are gone: reload once to pick up the new build.
const page = <K extends string>(load: () => Promise<Record<K, React.ComponentType>>, name: K) =>
  lazy(() => load().then((m) => ({ default: m[name] }), (err) => {
    const last = Number(sessionStorage.getItem("recall.reloadedAt") || 0);
    if (Date.now() - last > 30_000) { sessionStorage.setItem("recall.reloadedAt", String(Date.now())); location.reload(); }
    throw err;
  }));
const GraphPage = page(() => import("@/pages/GraphPage"), "GraphPage");
const TopicPage = page(() => import("@/pages/TopicPage"), "TopicPage");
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
