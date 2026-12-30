"use client";

import { useCallback, useEffect, useState } from "react";

import { apiRequest } from "@/lib/api";
import { labeller } from "@/lib/model-labels";

/** ``labels``: what the provider calls each model (claude-haiku-5-5), shown instead of the name this app uses for it. */
export type ChatModels = { default: string; models: string[]; labels?: Record<string, string>; /** The models that may search the web when a question asks for it. */ web_search?: string[] };

/** The picker's value for "let the server decide by intent" (agent chat only). */
export const AUTO = "auto";

function readChoice(key: string): string | null {
  try {
    return window.localStorage.getItem(key);
  } catch {
    return null; // private window or blocked storage: the picker still works, it just forgets
  }
}

function writeChoice(key: string, value: string) {
  try {
    window.localStorage.setItem(key, value);
  } catch {
    // a convenience only
  }
}

type Options = {
  /** Where this screen remembers the person's last choice, in their own browser. */
  storageKey: string;
  /** Offer "Auto" (the server routes by intent) and make it the default. Plain chat has no routing, so it does not. */
  auto: boolean;
};

/**
 * The models a person may pick, their current choice, and the `model` to send with a question.
 *
 * `model` is undefined whenever the choice is the server's own decision (the default model in chat, Auto in agent
 * chat), so the server stays free to change either. A remembered choice that is no longer allowed is ignored.
 */
export function useChatModels({ storageKey, auto }: Options) {
  const [info, setInfo] = useState<ChatModels | null>(null);
  const [stored, setStored] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    void (async () => {
      try {
        const loaded = await apiRequest<ChatModels>("/chat/models");
        if (cancelled || !loaded || !Array.isArray(loaded.models)) return;
        setStored(readChoice(storageKey));
        setInfo(loaded);
      } catch {
        // Without the list there is no picker and every question uses the server's default: nothing to report.
      }
    })();
    return () => { cancelled = true; };
  }, [storageKey]);

  const allowed = info !== null && stored !== null && (stored === AUTO ? auto : info.models.includes(stored));
  const choice = info === null ? null : allowed ? stored : auto ? AUTO : info.default;
  const model = info === null || choice === null ? undefined : auto ? (choice === AUTO ? undefined : choice) : choice === info.default ? undefined : choice;

  const choose = useCallback((value: string) => {
    setStored(value);
    writeChoice(storageKey, value);
  }, [storageKey]);

  const labels = info?.labels ?? {};
  /** What to show for a model: the provider's own id when it has one, else its name. */
  const labelOf = labeller(labels);
  /** The models that may search the web (none until a deployment turns it on for one). */
  const searchable = info?.web_search ?? [];
  return { models: info?.models ?? [], choice, model, choose, labelOf, searchable };
}
