"use client";
import { Copy } from "lucide-react";
import { useState } from "react";
import { Button } from "./button";

/** `label` names what is copied for people who cannot see where the button sits ("Copy trace id"). */
export function CopyButton({ text, label }: { text: string; label?: string }) {
  const [status, setStatus] = useState("");
  async function copy() {
    try { await navigator.clipboard.writeText(text); setStatus("Copied"); }
    catch { setStatus("Copy unavailable; select and copy the text."); }
  }
  return <span className="copy-action"><Button variant="ghost" onClick={() => void copy()} aria-label={label} icon={<Copy size={14} />}>Copy</Button><small role="status">{status}</small></span>;
}
