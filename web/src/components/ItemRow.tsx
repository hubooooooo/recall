import { Badge, PlatformMark } from "@/components/ui/badge";
import { Cover } from "@/components/Cover";
import type { Item } from "@/lib/api";
import { cn, duration, when } from "@/lib/utils";

const STATUS: Record<string, { text: string; tone: "warn" | "bad" | "muted" }> = {
  failed: { text: "处理失败", tone: "bad" },
  queued: { text: "排队中", tone: "muted" },
  fetching: { text: "获取中", tone: "muted" },
  transcribing: { text: "转写中", tone: "muted" },
  understanding: { text: "理解中", tone: "muted" },
  embedding: { text: "索引中", tone: "muted" },
  linking: { text: "串联中", tone: "muted" },
};

export function ItemRow({ item, onOpen, active }: { item: Item; onOpen: (id: number) => void; active?: boolean }) {
  const portrait = item.platform === "douyin";
  const status = item.stage !== "done" && item.stage !== "coarse" ? STATUS[item.stage] : null;
  return (
    <button type="button" onClick={() => onOpen(item.id)}
      className={cn("group flex w-full gap-4 rounded-[var(--radius-card)] px-3 py-3 text-left transition-colors hover:bg-black/[0.03]",
        active && "bg-accent-soft/60 hover:bg-accent-soft/60")}>
      <Cover item={item} className={cn("shrink-0", portrait ? "h-[84px] w-[63px]" : "h-[72px] w-[128px]")} />
      <div className="min-w-0 flex-1">
        <div className="line-clamp-2 text-[15px] font-medium leading-snug text-ink group-hover:text-accent-ink">{item.title || item.canonical_url}</div>
        <div className="mt-1 flex flex-wrap items-center gap-x-2.5 gap-y-1 text-xs text-muted">
          <PlatformMark platform={item.platform} />
          {item.author && <span className="max-w-40 truncate">{item.author}</span>}
          {item.collected_at && <span>{when(item.collected_at)}收藏</span>}
          {item.duration_s ? <span>{duration(item.duration_s)}</span> : null}
          {item.depth === "coarse" && item.stage === "coarse" && <Badge tone="outline">{item.needs_transcript ? "待转写" : "未精读"}</Badge>}
          {status && <Badge tone={status.tone}>{status.text}</Badge>}
          {item.outdated_status && <Badge tone="warn">可能过时</Badge>}
        </div>
        {item.match ? (
          <p className="mt-1.5 line-clamp-2 text-[13.5px] leading-relaxed text-ink-2">{item.match.text}</p>
        ) : item.summary_zh ? (
          <p className="mt-1.5 line-clamp-2 text-[13.5px] leading-relaxed text-ink-2">{item.summary_zh}</p>
        ) : null}
        {item.topics && item.topics.length > 0 && (
          <div className="mt-2 flex flex-wrap gap-1.5">
            {item.topics.slice(0, 3).map((t) => <Badge key={t.id} tone="accent">{t.name}</Badge>)}
          </div>
        )}
      </div>
    </button>
  );
}
