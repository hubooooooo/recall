import { useCallback } from "react";
import { useSearchParams } from "react-router";

/** The item open in the detail panel lives in the address (?item=<id>), so links and Back work. */
export function useItemParam(): [number | null, (id: number | null) => void] {
  const [params, setParams] = useSearchParams();
  const raw = params.get("item");
  const id = raw && /^\d+$/.test(raw) ? Number(raw) : null;
  const set = useCallback((next: number | null) => {
    setParams((current) => {
      const q = new URLSearchParams(current);
      if (next === null) q.delete("item"); else q.set("item", String(next));
      return q;
    });
  }, [setParams]);
  return [id, set];
}
