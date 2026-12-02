import { useMutation, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { api, type Proposal } from "@/lib/api";

/** Topic clean-up suggestions: nothing changes until the owner accepts one. */
export function ProposalList({ proposals }: { proposals: Proposal[] }) {
  const client = useQueryClient();
  const decide = useMutation({
    mutationFn: ({ id, decision }: { id: number; decision: "apply" | "dismiss" }) =>
      api(`/proposals/${id}`, { method: "POST", body: { decision } }),
    onSuccess: (_, v) => { toast(v.decision === "apply" ? "已整理" : "已忽略，以后不再提"); client.invalidateQueries(); },
    onError: (err) => toast((err as Error).message),
  });
  return (
    <ul className="divide-y divide-line">
      {proposals.map((p) => {
        const x = p.payload || {};
        const what = p.kind === "merge" ? `把「${x.from_name}」并入「${x.into_name}」` : `「${x.old_name}」改名为「${x.name}」`;
        return (
          <li key={p.id} className="py-3">
            <div className="flex flex-wrap items-center gap-2"><Badge>{p.category}</Badge><span className="text-[14.5px] font-medium text-ink">{what}</span></div>
            {p.reason && <p className="mt-1 text-[13px] leading-relaxed text-muted">{p.reason}</p>}
            <div className="mt-2 flex gap-2">
              <Button size="sm" disabled={decide.isPending} onClick={() => decide.mutate({ id: p.id, decision: "apply" })}>采纳</Button>
              <Button size="sm" variant="outline" disabled={decide.isPending} onClick={() => decide.mutate({ id: p.id, decision: "dismiss" })}>忽略</Button>
            </div>
          </li>
        );
      })}
    </ul>
  );
}
