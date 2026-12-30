"use client";

import { useCallback, useEffect, useState } from "react";

import { ApiError, apiRequest } from "@/lib/api";
import { parseGuardrails, type AgentGuardrails } from "@/lib/agent-guardrails";

export type GuardrailsState =
  | { status: "loading" }
  | { status: "ready"; guardrails: AgentGuardrails }
  /** An older server that does not report its guardrails, or an answer that is not a policy. */
  | { status: "missing" }
  | { status: "error"; message: string };

/** The organization-wide guardrails, read once when `enabled` first becomes true (the Guardrails tab being opened). */
export function useAgentGuardrails(enabled: boolean) {
  const [state, setState] = useState<GuardrailsState>({ status: "loading" });
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    if (!enabled) return;
    let current = true;
    queueMicrotask(() => { if (current) setState({ status: "loading" }); });
    apiRequest<unknown>("/agents/guardrails").then(
      (raw) => {
        if (!current) return;
        const guardrails = parseGuardrails(raw);
        setState(guardrails ? { status: "ready", guardrails } : { status: "missing" });
      },
      (caught: unknown) => {
        if (!current) return;
        if (caught instanceof ApiError && (caught.status === 404 || caught.status === 405)) setState({ status: "missing" });
        else setState({ status: "error", message: caught instanceof Error ? caught.message : "The guardrails could not be loaded." });
      }
    );
    return () => { current = false; };
  }, [enabled, attempt]);

  const retry = useCallback(() => setAttempt((value) => value + 1), []);
  return { state, retry };
}
