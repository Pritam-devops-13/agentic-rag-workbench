"use client";

import { LoaderCircle, UserMinus, UserPlus, Users } from "lucide-react";
import { useCallback, useEffect, useMemo, useState } from "react";

import { Button } from "@/components/ui/button";
import { Notice } from "@/components/ui/notice";
import { ApiError, apiRequest } from "@/lib/api";
import type { OrgGroup, OrgMember, SharedWith, SharedWithGroup } from "@/lib/types";

type Role = SharedWith["role"];

const ROLE_LABEL: Record<Role, string> = { viewer: "Can read", editor: "Can read and continue" };

/** Who a conversation is shared with, and the controls to add or remove people. Owner only (the server enforces it). */
export function SharePanel({ conversationId, ownerId }: { conversationId: string; ownerId: string }) {
  const [shared, setShared] = useState<SharedWith[]>([]);
  const [people, setPeople] = useState<OrgMember[]>([]);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState<string | null>(null);
  const [unavailable, setUnavailable] = useState(false);
  const [notice, setNotice] = useState<{ tone: "success" | "error"; text: string } | null>(null);
  const [choice, setChoice] = useState("");
  const [role, setRole] = useState<Role>("viewer");
  // Groups are optional (they need WorkOS Groups): when they cannot be loaded the section is simply not shown.
  const [groupShares, setGroupShares] = useState<SharedWithGroup[]>([]);
  const [orgGroups, setOrgGroups] = useState<OrgGroup[]>([]);
  const [groupsAvailable, setGroupsAvailable] = useState(false);
  const [groupChoice, setGroupChoice] = useState("");
  const [groupRole, setGroupRole] = useState<Role>("viewer");

  const base = `/conversations/${encodeURIComponent(conversationId)}/members`;
  const groupsBase = `/conversations/${encodeURIComponent(conversationId)}/groups`;

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const [current, members] = await Promise.all([apiRequest<SharedWith[]>(base), apiRequest<OrgMember[]>("/org/members")]);
      setShared(current);
      setPeople(members);
      setUnavailable(false);
      const [heldGroups, groups] = await Promise.allSettled([apiRequest<SharedWithGroup[]>(groupsBase), apiRequest<OrgGroup[]>("/org/groups")]);
      if (heldGroups.status === "fulfilled" && groups.status === "fulfilled") {
        setGroupShares(heldGroups.value);
        setOrgGroups(groups.value);
        setGroupsAvailable(true);
      } else {
        setGroupsAvailable(false);
      }
    } catch (caught) {
      if (caught instanceof ApiError && caught.status === 503) setUnavailable(true);
      else setNotice({ tone: "error", text: caught instanceof Error ? caught.message : "The sharing list could not be loaded." });
    } finally {
      setLoading(false);
    }
  }, [base, groupsBase]);

  useEffect(() => {
    queueMicrotask(() => void load());
  }, [load]);

  const groupCandidates = useMemo(() => {
    const taken = new Set(groupShares.map((item) => item.group_id));
    return orgGroups.filter((group) => !taken.has(group.id));
  }, [orgGroups, groupShares]);

  const candidates = useMemo(() => {
    const taken = new Set([ownerId, ...shared.map((item) => item.user_id)]);
    return people.filter((person) => !taken.has(person.user_id));
  }, [people, shared, ownerId]);

  async function share(userId: string, nextRole: Role) {
    setBusy(userId);
    setNotice(null);
    try {
      await apiRequest<SharedWith>(base, { method: "POST", body: JSON.stringify({ user_id: userId, role: nextRole }) });
      setChoice("");
      await load();
    } catch (caught) {
      setNotice({ tone: "error", text: caught instanceof Error ? caught.message : "The conversation could not be shared." });
    } finally {
      setBusy(null);
    }
  }

  async function shareGroup(groupId: string, nextRole: Role) {
    setBusy(`group:${groupId}`);
    setNotice(null);
    try {
      await apiRequest<SharedWithGroup>(groupsBase, { method: "POST", body: JSON.stringify({ group_id: groupId, role: nextRole }) });
      setGroupChoice("");
      await load();
    } catch (caught) {
      setNotice({ tone: "error", text: caught instanceof Error ? caught.message : "The conversation could not be shared with the group." });
    } finally {
      setBusy(null);
    }
  }

  async function removeGroup(group: SharedWithGroup) {
    setBusy(`group:${group.group_id}`);
    setNotice(null);
    try {
      await apiRequest<void>(`${groupsBase}/${encodeURIComponent(group.group_id)}`, { method: "DELETE" });
      setNotice({ tone: "success", text: `${group.name ?? "That group"} can no longer open this conversation, unless its members were also shared with one by one.` });
      await load();
    } catch (caught) {
      setNotice({ tone: "error", text: caught instanceof Error ? caught.message : "The group's access could not be removed." });
    } finally {
      setBusy(null);
    }
  }

  async function remove(person: SharedWith) {
    setBusy(person.user_id);
    setNotice(null);
    try {
      await apiRequest<void>(`${base}/${encodeURIComponent(person.user_id)}`, { method: "DELETE" });
      setNotice({ tone: "success", text: `${person.name ?? person.email ?? "That person"} can no longer open this conversation.` });
      await load();
    } catch (caught) {
      setNotice({ tone: "error", text: caught instanceof Error ? caught.message : "The access could not be removed." });
    } finally {
      setBusy(null);
    }
  }

  if (unavailable) {
    return <section className="share-panel" aria-label="Sharing"><p className="muted">Sharing conversations is not turned on for this workspace. Ask an administrator.</p></section>;
  }

  return (
    <section className="share-panel" aria-label="Sharing">
      <h3>Share this conversation</h3>
      <p className="muted">
        People you add can read everything in it, including messages added later. You can take the access away at any time.
      </p>
      {notice && <Notice tone={notice.tone} onDismiss={() => setNotice(null)}>{notice.text}</Notice>}

      {loading && !shared.length ? (
        <p className="muted"><LoaderCircle className="spin" size={14} aria-hidden="true" /> Loading…</p>
      ) : shared.length ? (
        <ul className="share-list">
          {shared.map((person) => (
            <li key={person.user_id}>
              <span className="share-list__who">
                <strong>{person.name ?? person.email ?? person.user_id}</strong>
                {person.name && person.email && <small className="muted">{person.email}</small>}
              </span>
              <label className="sr-only" htmlFor={`role-${person.user_id}`}>Access for {person.name ?? person.email ?? "this person"}</label>
              <select
                id={`role-${person.user_id}`}
                value={person.role}
                disabled={busy !== null}
                onChange={(event) => void share(person.user_id, event.target.value as Role)}
              >
                {(Object.keys(ROLE_LABEL) as Role[]).map((value) => <option key={value} value={value}>{ROLE_LABEL[value]}</option>)}
              </select>
              <Button
                variant="ghost"
                onClick={() => void remove(person)}
                disabled={busy !== null}
                icon={busy === person.user_id ? <LoaderCircle className="spin" size={15} /> : <UserMinus size={15} />}
                aria-label={`Remove ${person.name ?? person.email ?? "this person"}`}
              >
                Remove
              </Button>
            </li>
          ))}
        </ul>
      ) : (
        <p className="muted">Not shared with anyone yet.</p>
      )}

      <form className="share-add" onSubmit={(event) => { event.preventDefault(); if (choice) void share(choice, role); }}>
        <label className="field" htmlFor="share-person">
          <span>Add a person</span>
          <select id="share-person" value={choice} onChange={(event) => setChoice(event.target.value)} disabled={busy !== null || !candidates.length}>
            <option value="">{candidates.length ? "Choose someone in your organization" : "No one else to add"}</option>
            {candidates.map((person) => <option key={person.user_id} value={person.user_id}>{person.name} ({person.email})</option>)}
          </select>
        </label>
        <label className="field" htmlFor="share-role">
          <span>Access</span>
          <select id="share-role" value={role} onChange={(event) => setRole(event.target.value as Role)} disabled={busy !== null}>
            {(Object.keys(ROLE_LABEL) as Role[]).map((value) => <option key={value} value={value}>{ROLE_LABEL[value]}</option>)}
          </select>
        </label>
        <Button type="submit" disabled={!choice || busy !== null} icon={busy === choice && choice ? <LoaderCircle className="spin" size={16} /> : <UserPlus size={16} />}>
          Share
        </Button>
      </form>

      {groupsAvailable && (
        <section className="share-groups" aria-label="Groups">
          <h4>Groups</h4>
          <p className="muted">Everyone in a group has this access, and loses it when they leave the group.</p>
          {groupShares.length ? (
            <ul className="share-list">
              {groupShares.map((group) => (
                <li key={group.group_id}>
                  <span className="share-list__who"><strong>{group.name ?? group.group_id}</strong></span>
                  <label className="sr-only" htmlFor={`group-role-${group.group_id}`}>Access for group {group.name ?? group.group_id}</label>
                  <select id={`group-role-${group.group_id}`} value={group.role} disabled={busy !== null} onChange={(event) => void shareGroup(group.group_id, event.target.value as Role)}>
                    {(Object.keys(ROLE_LABEL) as Role[]).map((value) => <option key={value} value={value}>{ROLE_LABEL[value]}</option>)}
                  </select>
                  <Button variant="ghost" onClick={() => void removeGroup(group)} disabled={busy !== null} icon={busy === `group:${group.group_id}` ? <LoaderCircle className="spin" size={15} /> : <UserMinus size={15} />} aria-label={`Remove group ${group.name ?? group.group_id}`}>
                    Remove
                  </Button>
                </li>
              ))}
            </ul>
          ) : (
            <p className="muted">Not shared with any group.</p>
          )}
          <form className="share-add" onSubmit={(event) => { event.preventDefault(); if (groupChoice) void shareGroup(groupChoice, groupRole); }}>
            <label className="field" htmlFor="share-group">
              <span>Add a group</span>
              <select id="share-group" value={groupChoice} onChange={(event) => setGroupChoice(event.target.value)} disabled={busy !== null || !groupCandidates.length}>
                <option value="">{groupCandidates.length ? "Choose a group" : orgGroups.length ? "Every group has it" : "Your organization has no groups yet"}</option>
                {groupCandidates.map((group) => <option key={group.id} value={group.id}>{group.name}</option>)}
              </select>
            </label>
            <label className="field" htmlFor="share-group-role">
              <span>Group access</span>
              <select id="share-group-role" value={groupRole} onChange={(event) => setGroupRole(event.target.value as Role)} disabled={busy !== null}>
                {(Object.keys(ROLE_LABEL) as Role[]).map((value) => <option key={value} value={value}>{ROLE_LABEL[value]}</option>)}
              </select>
            </label>
            <Button type="submit" disabled={!groupChoice || busy !== null} icon={busy === `group:${groupChoice}` && groupChoice ? <LoaderCircle className="spin" size={16} /> : <Users size={16} />}>
              Share with group
            </Button>
          </form>
        </section>
      )}
    </section>
  );
}
