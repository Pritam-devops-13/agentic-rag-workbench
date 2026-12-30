"use client";

import { useEffect, useState } from "react";

import { apiRequest } from "@/lib/api";
import { labeller, type ModelLabels } from "@/lib/model-labels";

/** A function that names a model as its provider does, for a screen that shows models but does not pick one (a channel's answers,
 *  the agent studio). The names show until the labels arrive, and for good if they cannot be read: a label is never worth an error. */
export function useModelLabels(): (name: string) => string {
  const [labels, setLabels] = useState<ModelLabels>({});
  useEffect(() => {
    let cancelled = false;
    void (async () => {
      try {
        const loaded = await apiRequest<{ labels?: ModelLabels }>("/chat/models");
        if (!cancelled && loaded && typeof loaded.labels === "object" && loaded.labels !== null) setLabels(loaded.labels);
      } catch {
        // the names are shown instead
      }
    })();
    return () => { cancelled = true; };
  }, []);
  return labeller(labels);
}
