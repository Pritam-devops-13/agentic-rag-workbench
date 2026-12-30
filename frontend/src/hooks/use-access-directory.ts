"use client";

import { useCallback, useEffect, useRef, useState } from "react";

import { apiRequest } from "@/lib/api";
import type { OrgGroup, OrgMember } from "@/lib/types";

export type DirectoryPerson = { id: string; name: string; email: string };
export type DirectoryGroup = { id: string; name: string };
export type AccessDirectory = { people: DirectoryPerson[]; groups: DirectoryGroup[]; loading: boolean; error: string | null };

const messageOf = (caught: unknown, fallback: string) => (caught instanceof Error ? caught.message : fallback);

/** The people and groups to pick from, read with two cheap calls (a member list and a group list) instead of the access snapshot,
 *  which asks WorkOS about every person and group. The ids are the ones the snapshot and the subject request use: a member's
 *  user id and a group's id. One of the two lists failing leaves the other usable. */
export function useAccessDirectory(): AccessDirectory {
  const [state, setState] = useState<AccessDirectory>({ people: [], groups: [], loading: true, error: null });
  const started = useRef(false);

  const load = useCallback(async () => {
    const [members, groups] = await Promise.allSettled([apiRequest<OrgMember[]>("/org/members"), apiRequest<OrgGroup[]>("/org/groups")]);
    const failed = [members.status === "rejected" ? "people" : null, groups.status === "rejected" ? "groups" : null].filter(Boolean);
    setState({
      people: members.status === "fulfilled" && Array.isArray(members.value) ? members.value.map((member) => ({ id: member.user_id, name: member.name, email: member.email })) : [],
      groups: groups.status === "fulfilled" && Array.isArray(groups.value) ? groups.value.map((group) => ({ id: group.id, name: group.name })) : [],
      loading: false,
      error: failed.length ? `The ${failed.join(" and ")} could not be loaded. ${messageOf(members.status === "rejected" ? members.reason : groups.status === "rejected" ? groups.reason : null, "")}`.trim() : null
    });
  }, []);

  useEffect(() => {
    if (started.current) return;
    started.current = true;
    queueMicrotask(() => void load());
  }, [load]);

  return state;
}
