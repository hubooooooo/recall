import { useSyncExternalStore } from "react";

/** True while the media query matches, e.g. useMediaQuery("(min-width: 1024px)"). */
export function useMediaQuery(query: string): boolean {
  return useSyncExternalStore(
    (onChange) => { const m = matchMedia(query); m.addEventListener("change", onChange); return () => m.removeEventListener("change", onChange); },
    () => matchMedia(query).matches,
  );
}
