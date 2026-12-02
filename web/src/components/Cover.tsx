import { useState } from "react";
import { coverUrl } from "@/lib/api";
import { cn, platformColor, platformName } from "@/lib/utils";

/** A saved item's cover from Recall's local copy, or a quiet plate with the platform's colour. */
export function Cover({ item, className }: { item: { id: number; cover_url?: string; platform: string }; className?: string }) {
  const [failed, setFailed] = useState(false);
  const src = coverUrl(item);
  if (!src || failed) {
    return (
      <div className={cn("grid place-items-center overflow-hidden rounded-lg bg-sidebar text-[11px] text-faint", className)}>
        <span className="flex items-center gap-1.5">
          <i className="size-1.5 rounded-full" style={{ background: platformColor(item.platform) }} />
          {platformName(item.platform)}
        </span>
      </div>
    );
  }
  return <img src={src} alt="" loading="lazy" decoding="async" onError={() => setFailed(true)}
    className={cn("rounded-lg bg-sidebar object-cover", className)} />;
}
