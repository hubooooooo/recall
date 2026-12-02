import { Link } from "react-router";
import { ChevronRight } from "lucide-react";
import { Page, PageHeader } from "@/components/PageHeader";
import { MORE_PAGES } from "@/lib/nav";

/** Phones: the pages that don't fit in the bottom tabs. */
export function MorePage() {
  return (
    <Page>
      <PageHeader title="更多" />
      <ul className="mt-5 divide-y divide-line overflow-hidden rounded-[var(--radius-card)] border border-line bg-panel">
        {MORE_PAGES.map(({ to, label, icon: Icon }) => (
          <li key={to}>
            <Link to={to} className="flex h-13 items-center gap-3 px-4 text-[15px] active:bg-black/[0.04]">
              <Icon className="size-[18px] text-muted" /> {label}<ChevronRight className="ml-auto size-4 text-faint" />
            </Link>
          </li>
        ))}
      </ul>
    </Page>
  );
}
