import { api, type Source } from "@/lib/api";

/** Read new favourites now from every platform. One marked "needs login" is tried as well: only a
 *  read that works clears that mark, so skipping it would leave it out even after the login. */
export async function grabAll(): Promise<void> {
  const { sources } = await api<{ sources: Source[] }>("/sources");
  await Promise.all(sources.map((s) => api(`/sources/${s.id}/sync`, { method: "POST" })));
}
