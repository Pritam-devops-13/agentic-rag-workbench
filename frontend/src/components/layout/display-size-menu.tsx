"use client";

import { Check, ChevronDown, ZoomIn } from "lucide-react";
import { useEffect, useRef, useState } from "react";

import { applyDisplaySize, DEFAULT_DISPLAY_SIZE, DISPLAY_SIZES, readDisplaySize, type DisplaySize } from "@/lib/display-size";

/** The "Zoom" button of the top bar: a short menu of Compact, Standard and Large for the content area (Standard is the default). */
export function DisplaySizeMenu() {
  const [size, setSize] = useState<DisplaySize>(DEFAULT_DISPLAY_SIZE);
  const [open, setOpen] = useState(false);
  const root = useRef<HTMLDivElement>(null);
  const current = DISPLAY_SIZES.find((item) => item.id === size) ?? DISPLAY_SIZES[1];

  useEffect(() => {
    queueMicrotask(() => {
      const stored = readDisplaySize();
      setSize(stored);
      document.documentElement.dataset.display = stored;
    });
  }, []);

  useEffect(() => {
    if (!open) return;
    const outside = (event: MouseEvent) => { if (!root.current?.contains(event.target as Node)) setOpen(false); };
    document.addEventListener("mousedown", outside);
    return () => document.removeEventListener("mousedown", outside);
  }, [open]);

  return (
    <div className="display-size" ref={root} onKeyDown={(event) => { if (event.key === "Escape") setOpen(false); }}>
      <button type="button" className="display-size__button" aria-haspopup="menu" aria-expanded={open} aria-label={`Zoom, ${current.label}`} title="Zoom the page content" onClick={() => setOpen(!open)}>
        <ZoomIn size={18} aria-hidden="true" /><span>{current.label}</span><ChevronDown size={14} aria-hidden="true" />
      </button>
      {open && (
        <div className="display-size__menu" role="menu" aria-label="Zoom">
          <p>Zoom</p>
          {DISPLAY_SIZES.map((item) => (
            <button key={item.id} type="button" role="menuitemradio" aria-checked={item.id === size} data-size={item.id} className={item.id === size ? "is-active" : ""} onClick={() => { setSize(item.id); applyDisplaySize(item.id); setOpen(false); }}>
              <span><strong>{item.label}</strong><small>{item.hint}</small></span>
              {item.id === size && <Check size={16} aria-hidden="true" />}
            </button>
          ))}
        </div>
      )}
    </div>
  );
}
