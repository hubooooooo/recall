import { useState } from "react";
import * as Dialog from "@radix-ui/react-dialog";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { api, type Item } from "@/lib/api";
import { refreshItemViews } from "@/lib/refresh";
import { useItemParam } from "@/lib/useItemParam";

/** Save a link (or pasted share text) to the second brain, then open it. */
export function useAddLink() {
  const client = useQueryClient();
  const [, openItem] = useItemParam();
  return useMutation({
    mutationFn: (text: string) => api<{ item: Item; created: boolean }>("/items", { method: "POST", body: { text } }),
    onSuccess: (d) => {
      toast(d.created ? "已添加，正在处理" : "这条之前已经收藏过了");
      refreshItemViews(client);
      openItem(d.item.id);
    },
    onError: (e) => toast((e as Error).message),
  });
}

export function AddLinkDialog({ open, onOpenChange }: { open: boolean; onOpenChange: (o: boolean) => void }) {
  const [text, setText] = useState("");
  const add = useAddLink();
  const submit = () => {
    const t = text.trim();
    if (!t || add.isPending) return;
    add.mutate(t, { onSuccess: () => { setText(""); onOpenChange(false); } });
  };
  return (
    <Dialog.Root open={open} onOpenChange={onOpenChange}>
      <Dialog.Portal>
        <Dialog.Overlay className="fixed inset-0 z-40 bg-black/25" />
        <Dialog.Content aria-describedby={undefined}
          className="fixed left-1/2 top-[18vh] z-50 w-[calc(100%-24px)] max-w-[520px] -translate-x-1/2 rounded-2xl bg-panel p-5 shadow-[0_20px_60px_rgba(0,0,0,.18)]">
          <Dialog.Title className="text-[16px] font-semibold">添加到第二大脑</Dialog.Title>
          <p className="mt-1 text-[13px] text-muted">粘贴一个链接，或 App 里「分享 → 复制」得到的整段文字。</p>
          <form className="mt-3" onSubmit={(e) => { e.preventDefault(); submit(); }}>
            <textarea value={text} onChange={(e) => setText(e.target.value)} rows={3} autoFocus aria-label="链接或分享文字"
              onKeyDown={(e) => { if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) submit(); }}
              className="w-full resize-none rounded-[10px] border border-line-strong bg-panel px-3 py-2 text-[14px] outline-none focus:border-accent" />
            <div className="mt-3 flex justify-end gap-2">
              <Dialog.Close asChild><Button type="button" variant="outline" size="sm">取消</Button></Dialog.Close>
              <Button type="submit" size="sm" disabled={!text.trim() || add.isPending}>{add.isPending ? "添加中…" : "添加"}</Button>
            </div>
          </form>
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}
