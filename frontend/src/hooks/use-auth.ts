"use client";

import { useCallback, useEffect, useState } from "react";

import { ApiError, apiRequest, resetCsrfToken } from "@/lib/api";
import type { User } from "@/lib/types";

/** After signing out the user lands on the workspace home with a flag the sign-in page turns into a "signed out" notice. */
function leaveWorkspace() {
  window.location.replace("/app?signed_out=1");
}

export function useAuth() {
  const [user, setUser] = useState<User | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      setUser(await apiRequest<User>("/auth/me"));
    } catch (caught) {
      if (caught instanceof ApiError && caught.status === 401) {
        setUser(null);
      } else {
        setError(caught instanceof Error ? caught.message : "Authentication is unavailable.");
      }
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    queueMicrotask(() => void load());
  }, [load]);

  useEffect(() => {
    const handleUnauthorized = () => setUser(null);
    window.addEventListener("ai-lab:unauthorized", handleUnauthorized);
    return () => window.removeEventListener("ai-lab:unauthorized", handleUnauthorized);
  }, []);

  /** `switchAccount` asks the identity provider to let the person pick another account instead of reusing the current one. */
  const signIn = useCallback((options?: { switchAccount?: boolean }) => {
    const returnTo = `${window.location.origin}${window.location.pathname}`;
    const prompt = options?.switchAccount ? "&prompt=select_account" : "";
    window.location.assign(`/backend/auth/login?return_to=${encodeURIComponent(returnTo)}${prompt}`);
  }, []);

  const signOut = useCallback(async () => {
    setError(null);
    try {
      await apiRequest<{ message: string }>("/auth/logout", { method: "POST" });
      resetCsrfToken();
      leaveWorkspace();
    } catch (caught) {
      if (caught instanceof ApiError && caught.status === 401) {
        resetCsrfToken();
        leaveWorkspace();
      } else {
        setError(caught instanceof Error ? caught.message : "Sign out is temporarily unavailable.");
      }
    }
  }, []);

  return { user, loading, error, retry: load, signIn, signOut };
}
