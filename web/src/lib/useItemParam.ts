import { useCallback } from "react";
import { useLocation, useNavigate, useSearchParams } from "react-router";

type DrawerState = { itemDrawer?: boolean } | null;

/** The item open in the detail panel lives in the address (?item=<id>), so links and Back work.
 *  Opening adds one history entry; switching items inside the panel replaces it; closing goes back
 *  to the page underneath, so Back never reopens a panel that was just closed. */
export function useItemParam(): [number | null, (id: number | null) => void] {
  const [params, setParams] = useSearchParams();
  const location = useLocation();
  const navigate = useNavigate();
  const raw = params.get("item");
  const id = raw && /^\d+$/.test(raw) ? Number(raw) : null;
  const openedHere = !!(location.state as DrawerState)?.itemDrawer;
  const set = useCallback((next: number | null) => {
    if (next === null && openedHere) {
      navigate(-1);
      return;
    }
    const already = params.has("item");
    setParams((current) => {
      const q = new URLSearchParams(current);
      if (next === null) q.delete("item"); else q.set("item", String(next));
      return q;
    }, next === null || already ? { replace: true, state: location.state } : { state: { itemDrawer: true } });
  }, [params, setParams, navigate, openedHere, location.state]);
  return [id, set];
}
