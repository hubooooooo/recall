import type { ComponentProps } from "react";
import Markdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { useItemParam } from "@/lib/useItemParam";

/** Markdown (no raw HTML) whose [n] markers become chips that open the cited item. */
export function CitedMarkdown({ text, numberToItem, className = "md" }: { text: string; numberToItem: Map<number, number>; className?: string }) {
  const linked = text.replace(/\[(\d+)\](?!\()/g, (m, n) => (numberToItem.has(Number(n)) ? `[${n}](#cite-${n}-${numberToItem.get(Number(n))})` : m));
  return <div className={className}><Markdown remarkPlugins={[remarkGfm]} components={{ a: Cite }}>{linked}</Markdown></div>;
}

export function Cite({ href, children, ...rest }: ComponentProps<"a">) {
  const [, openItem] = useItemParam();
  const m = href?.match(/^#cite-(\d+)-(\d+)$/);
  if (m) {
    return (
      <button type="button" onClick={() => openItem(Number(m[2]))} title="打开这条出处"
        className="mx-0.5 inline-grid h-[18px] min-w-[18px] -translate-y-px place-items-center rounded-[5px] bg-accent-soft px-1 align-middle font-sans text-[11px] font-medium text-accent-ink hover:bg-accent hover:text-white">
        {m[1]}
      </button>
    );
  }
  return <a href={href} target="_blank" rel="noopener noreferrer" {...rest}>{children}</a>;
}

/** Points with their cited items as chips (topic pages, weekly summaries). */
export function PointList({ points, numberOf }: { points: { text: string; items?: number[]; when?: string }[]; numberOf: Map<number, number> }) {
  const [, openItem] = useItemParam();
  return (
    <ul className="md">
      {points.map((p, i) => (
        <li key={i}>
          {p.when && <strong className="mr-1">{p.when}</strong>}{p.text}
          {(p.items || []).filter((id) => numberOf.has(id)).map((id) => (
            <button key={id} type="button" onClick={() => openItem(id)} title="打开这条出处"
              className="mx-0.5 inline-grid h-[18px] min-w-[18px] -translate-y-px place-items-center rounded-[5px] bg-accent-soft px-1 align-middle text-[11px] font-medium text-accent-ink hover:bg-accent hover:text-white">
              {numberOf.get(id)}
            </button>
          ))}
        </li>
      ))}
    </ul>
  );
}
