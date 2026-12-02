import type { ReactNode } from "react";

export function PageHeader({ title, subtitle, actions }: { title: string; subtitle?: ReactNode; actions?: ReactNode }) {
  return (
    <header className="flex flex-wrap items-end justify-between gap-3">
      <div className="min-w-0">
        <h1 className="text-[24px] font-semibold tracking-tight text-ink">{title}</h1>
        {subtitle && <p className="mt-1 text-[13.5px] text-muted">{subtitle}</p>}
      </div>
      {actions && <div className="flex flex-wrap gap-2">{actions}</div>}
    </header>
  );
}

/** The scrolling column most pages use. */
export function Page({ children, wide }: { children: ReactNode; wide?: boolean }) {
  return (
    <div className="scroll-quiet h-full overflow-y-auto">
      <div className={`mx-auto ${wide ? "max-w-[1100px]" : "max-w-[860px]"} px-4 pb-16 pt-7 sm:px-8`}>{children}</div>
    </div>
  );
}
