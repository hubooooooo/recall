import * as T from "@radix-ui/react-tabs";
import type { ComponentProps } from "react";
import { cn } from "@/lib/utils";

export const Tabs = T.Root;
export function TabsList({ className, ...props }: ComponentProps<typeof T.List>) {
  return <T.List className={cn("flex gap-5 border-b border-line", className)} {...props} />;
}
export function TabsTrigger({ className, ...props }: ComponentProps<typeof T.Trigger>) {
  return <T.Trigger className={cn("-mb-px border-b-2 border-transparent pb-2.5 text-sm text-muted hover:text-ink " +
    "data-[state=active]:border-ink data-[state=active]:font-medium data-[state=active]:text-ink", className)} {...props} />;
}
export const TabsContent = T.Content;
