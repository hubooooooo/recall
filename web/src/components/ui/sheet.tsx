import * as Dialog from "@radix-ui/react-dialog";
import { X } from "lucide-react";
import type { ReactNode } from "react";
import { cn } from "@/lib/utils";

/** A panel sliding in from the right (full screen on phones). */
export function Sheet({ open, onOpenChange, title, children, className }: {
  open: boolean; onOpenChange: (open: boolean) => void; title: string; children: ReactNode; className?: string;
}) {
  return (
    <Dialog.Root open={open} onOpenChange={onOpenChange}>
      <Dialog.Portal>
        <Dialog.Overlay className="fixed inset-0 z-40 bg-black/20 data-[state=open]:animate-[fade-in_.15s_ease-out]" />
        <Dialog.Content aria-describedby={undefined}
          className={cn("fixed inset-y-0 right-0 z-50 flex w-full flex-col bg-panel shadow-[0_0_40px_rgba(0,0,0,.12)] outline-none " +
            "sm:w-[560px] sm:border-l sm:border-line data-[state=open]:animate-[slide-in_.2s_ease-out]", className)}>
          <Dialog.Title className="sr-only">{title}</Dialog.Title>
          <Dialog.Close className="absolute right-3 top-3 z-10 grid size-9 place-items-center rounded-full bg-panel/90 text-muted hover:bg-sidebar hover:text-ink" aria-label="关闭">
            <X className="size-5" />
          </Dialog.Close>
          {children}
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}
