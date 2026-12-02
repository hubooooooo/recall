import * as Dialog from "@radix-ui/react-dialog";
import { Button } from "@/components/ui/button";

/** A small yes/no dialog for actions that cannot be undone. */
export function Confirm({ open, onOpenChange, title, body, confirmText = "确定", danger, onConfirm }: {
  open: boolean; onOpenChange: (o: boolean) => void; title: string; body: string; confirmText?: string; danger?: boolean; onConfirm: () => void;
}) {
  return (
    <Dialog.Root open={open} onOpenChange={onOpenChange}>
      <Dialog.Portal>
        <Dialog.Overlay className="fixed inset-0 z-[60] bg-black/25" />
        <Dialog.Content aria-describedby={undefined}
          className="fixed left-1/2 top-1/2 z-[60] w-[calc(100%-32px)] max-w-[400px] -translate-x-1/2 -translate-y-1/2 rounded-2xl bg-panel p-5 shadow-[0_20px_60px_rgba(0,0,0,.2)]">
          <Dialog.Title className="text-[16px] font-semibold">{title}</Dialog.Title>
          <p className="mt-2 text-[14px] leading-relaxed text-muted">{body}</p>
          <div className="mt-5 flex justify-end gap-2">
            <Dialog.Close asChild><Button variant="outline" size="sm">取消</Button></Dialog.Close>
            <Button size="sm" className={danger ? "bg-bad hover:bg-bad/90" : ""} onClick={() => { onOpenChange(false); onConfirm(); }}>{confirmText}</Button>
          </div>
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}
