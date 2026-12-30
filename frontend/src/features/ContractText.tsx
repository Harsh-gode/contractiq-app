import { useEffect, useRef } from "react";
import { VERDICT } from "../labels";
import type { Clause, Contract, FindingView } from "../types";

interface Segment {
  text: string;
  view: FindingView | null;
}

/** Cut a clause at the edges of its evidence. Where passages overlap, the shortest one wins. */
function segments(contract: Contract, clause: Clause, findings: FindingView[]): Segment[] {
  const marks = findings.filter((v) => v.provision?.evidence.clause_id === clause.id);
  const cuts = new Set([clause.start, clause.end]);
  for (const { provision } of marks) {
    cuts.add(provision!.evidence.start);
    cuts.add(provision!.evidence.end);
  }
  const points = [...cuts].sort((a, b) => a - b);
  return points.slice(0, -1).map((start, i) => {
    const end = points[i + 1]!;
    const covering = marks
      .filter((v) => v.provision!.evidence.start <= start && v.provision!.evidence.end >= end)
      .sort((a, b) => a.provision!.evidence.text.length - b.provision!.evidence.text.length);
    return { text: contract.canonical_text.slice(start, end), view: covering[0] ?? null };
  });
}

export function ContractText({
  contract,
  findings,
  selectedId,
  onSelect,
}: {
  contract: Contract;
  findings: FindingView[];
  selectedId: string | null;
  onSelect: (id: string) => void;
}) {
  const active = useRef<HTMLElement>(null);
  useEffect(() => {
    // Scrolling the page itself would pull the reader away on small screens.
    if (window.matchMedia("(min-width: 64rem)").matches) {
      active.current?.scrollIntoView({ block: "center" });
    }
  }, [selectedId]);

  let anchored = false;
  return (
    <section aria-label="Contract" className="px-6 py-6 lg:overflow-y-auto">
      <article className="mx-auto max-w-2xl space-y-4 rounded-sm border border-line bg-white px-8 py-8 font-contract text-[0.95rem] leading-7">
        {contract.clauses.map((clause) => (
          <p key={clause.id} className="whitespace-pre-wrap">
            {segments(contract, clause, findings).map(({ text, view }, index) => {
              if (!view) return <span key={index}>{text}</span>;
              const { finding } = view.bundle;
              const selected = finding.id === selectedId;
              const first = selected && !anchored;
              if (first) anchored = true;
              return (
                <mark
                  key={index}
                  ref={first ? active : undefined}
                  onClick={() => onSelect(finding.id)}
                  className={`cursor-pointer rounded-sm text-ink underline decoration-2 underline-offset-4 ${
                    selected ? VERDICT[finding.verdict].mark : "bg-transparent decoration-line"
                  }`}
                >
                  {text}
                </mark>
              );
            })}
          </p>
        ))}
      </article>
    </section>
  );
}
