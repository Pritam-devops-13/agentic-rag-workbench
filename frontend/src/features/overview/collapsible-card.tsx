"use client";

import { ChevronDown } from "lucide-react";
import { useId, useState, type ReactNode } from "react";

/** A card that opens and closes with a short height and fade transition. The header is a real button (Enter and Space work, the
 *  state is in `aria-expanded`); while closed the content is `inert`, so it cannot be tabbed into or read out. */
export function CollapsibleCard({ title, subtitle, icon, className = "", onOpen, children }: { title: string; subtitle: string; icon: ReactNode; className?: string; onOpen?: () => void; children: ReactNode }) {
  const [open, setOpen] = useState(false);
  const bodyId = useId();
  const toggle = () => {
    const next = !open;
    setOpen(next);
    if (next) onOpen?.();
  };
  return (
    <section className={`architecture collapsible ${className}`} data-open={open}>
      <h3 className="collapsible__head">
        <button type="button" aria-expanded={open} aria-controls={bodyId} onClick={toggle}>
          {icon}
          <span><strong>{title}</strong><small>{subtitle}</small></span>
          <ChevronDown size={17} aria-hidden="true" />
        </button>
      </h3>
      <div className="collapsible__body" id={bodyId} role="region" aria-label={title}>
        <div className="collapsible__inner" inert={!open}>{children}</div>
      </div>
    </section>
  );
}
