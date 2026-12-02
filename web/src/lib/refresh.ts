import type { QueryClient } from "@tanstack/react-query";

/** Everything that lists saved items: refresh it after an item changes or goes away. */
export function refreshItemViews(client: QueryClient, id?: number) {
  for (const key of [["items"], ["search"], ["topic"], ["actions"], ["status"], ["map-graph"], ["insights"], ["trail"], ["trail-feed"]]) {
    client.invalidateQueries({ queryKey: key });
  }
  if (id !== undefined) client.invalidateQueries({ queryKey: ["item", id] });
}

/** Stages on the way to done: such an item is worth checking again shortly. */
export const IN_PROGRESS = ["queued", "fetching", "transcribing", "understanding", "embedding", "linking"];
export const inProgress = (stage?: string) => !!stage && IN_PROGRESS.includes(stage);
