"use client";

import { useCallback, useEffect, useState } from "react";

import { apiRequest } from "@/lib/api";
import type { AccessModel, OrgMember } from "@/lib/types";

export type AccessNotice = { tone: "success" | "error"; text: string };

const SESSION_NOTE = "It takes full effect when their session refreshes, within about five minutes.";

const messageOf = (caught: unknown, fallback: string) => (caught instanceof Error ? caught.message : fallback);

/** The people of the organization and the access model, with the three things an administrator can do to a person. */
export function useOrgAccess() {
  const [people, setPeople] = useState<OrgMember[]>([]);
  const [model, setModel] = useState<AccessModel | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [modelError, setModelError] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [notice, setNotice] = useState<AccessNotice | null>(null);

  const refresh = useCallback(async () => {
    setLoading(true);
    setError(null);
    const [members, access] = await Promise.allSettled([apiRequest<OrgMember[]>("/org/members"), apiRequest<AccessModel>("/org/model")]);
    if (members.status === "fulfilled") setPeople(members.value);
    else {
      setPeople([]);
      setError(messageOf(members.reason, "The people of your organization could not be loaded."));
    }
    if (access.status === "fulfilled") {
      setModel(access.value);
      setModelError(null);
    } else {
      setModel(null);
      setModelError(messageOf(access.reason, "The access model could not be loaded."));
    }
    setLoading(false);
  }, []);

  useEffect(() => {
    queueMicrotask(() => void refresh());
  }, [refresh]);

  const changeRole = useCallback(async (person: OrgMember, role: string) => {
    setBusy(person.user_id);
    setNotice(null);
    try {
      const updated = await apiRequest<OrgMember>(`/org/members/${encodeURIComponent(person.user_id)}`, { method: "PATCH", body: JSON.stringify({ role }) });
      setPeople((current) => current.map((item) => (item.user_id === person.user_id ? { ...item, role: updated.role } : item)));
      setNotice({ tone: "success", text: `${person.name} is now ${role}. ${SESSION_NOTE}` });
      return true;
    } catch (caught) {
      setNotice({ tone: "error", text: messageOf(caught, "The role could not be changed.") });
      return false;
    } finally {
      setBusy(null);
    }
  }, []);

  const remove = useCallback(async (person: OrgMember) => {
    setBusy(person.user_id);
    setNotice(null);
    try {
      await apiRequest<void>(`/org/members/${encodeURIComponent(person.user_id)}`, { method: "DELETE" });
      setPeople((current) => current.filter((item) => item.user_id !== person.user_id));
      setNotice({ tone: "success", text: `${person.name} was removed from the organization. ${SESSION_NOTE}` });
    } catch (caught) {
      setNotice({ tone: "error", text: messageOf(caught, "The person could not be removed.") });
    } finally {
      setBusy(null);
    }
  }, []);

  return { people, model, loading, error, modelError, busy, notice, dismissNotice: () => setNotice(null), refresh, changeRole, remove };
}
