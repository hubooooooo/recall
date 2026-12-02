import type { HTMLAttributes } from "react";
import { cn, platformColor, platformName } from "@/lib/utils";

const TONES = {
  muted: "bg-black/[0.045] text-ink-2",
  accent: "bg-accent-soft text-accent-ink",
  good: "bg-[#E7F4EE] text-good",
  warn: "bg-[#FBF0E1] text-warn",
  bad: "bg-[#FBE9E7] text-bad",
  outline: "border border-line text-muted",
} as const;

export function Badge({ tone = "muted", className, ...props }: HTMLAttributes<HTMLSpanElement> & { tone?: keyof typeof TONES }) {
  return <span className={cn("inline-flex items-center gap-1 rounded-md px-1.5 py-0.5 text-xs leading-4", TONES[tone], className)} {...props} />;
}

export function PlatformMark({ platform, className }: { platform: string; className?: string }) {
  return (
    <span className={cn("inline-flex items-center gap-1.5 text-xs text-muted", className)}>
      <i className="inline-block size-1.5 rounded-full" style={{ background: platformColor(platform) }} />
      {platformName(platform)}
    </span>
  );
}
