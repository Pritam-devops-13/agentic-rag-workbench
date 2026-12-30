/** What the platform supervisor sees when managing organizations (GET/POST /platform/organizations and the people of one):
 *  names, e-mail addresses and roles, never anything anyone asked or answered. */

import type { BudgetState } from "@/lib/limits";

/** One organization on the list. The people, models and budget are optional: an API that predates them leaves them out, and WorkOS or
 *  the limits store may be unreachable for one of them (a count is then null, shown as a dash). */
export type OrganizationItem = {
  tenant_id: string;
  name: string | null;
  /** Its e-mail domains: verified, pending (added, but they grant nothing until verified in WorkOS) or failed. */
  domains?: Array<{ domain: string; state: "verified" | "pending" | "failed" }>;
  created_at?: string | null;
  members?: number | null;
  admins?: number | null;
  /** The models it actually gets; null means every model. `models_from` says why: its own list, the platform default, or no limit. */
  models?: string[] | null;
  models_from?: "own" | "default" | "all" | "unknown";
  budget?: { monthly_budget_usd: number; mode: string; spent_usd: number; percent: number | null; state: BudgetState } | null;
  spent_usd?: number;
};
export type Member = { user_id: string; name: string; email: string; role: string };
export type PendingInvitation = { id: string; email: string; role: string | null; state: "pending" | "expired"; expires_at: string; created_at: string };

export const MAX_DOMAINS = 10;
export const DOMAIN_HINT = "Enter a domain such as acme.com: no http://, no @, no path.";
const DOMAIN = /^(?=.{4,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$/;
const PUBLIC_DOMAINS = new Set(["gmail.com", "googlemail.com", "outlook.com", "hotmail.com", "live.com", "msn.com", "yahoo.com", "icloud.com", "me.com", "aol.com", "proton.me", "protonmail.com", "gmx.com", "mail.com", "zoho.com"]);

/** Why an organization's optional domain will not do, or null (blank is fine). The server checks the same. */
export function domainProblem(text: string): string | null {
  const clean = text.trim().toLowerCase();
  if (clean === "") return null;
  if (!DOMAIN.test(clean)) return DOMAIN_HINT;
  if (PUBLIC_DOMAINS.has(clean)) return "That is a public mail provider, not a company's own domain.";
  return null;
}

/** A domain as it will be sent: trimmed and lower-cased. */
export const normalizeDomain = (text: string): string => text.trim().toLowerCase();

export const UNNAMED = "Unnamed organization";

/** An organization by its name, never its WorkOS id: an organization WorkOS gave no name is "Unnamed organization". */
export const organizationName = (org: { name: string | null }): string => org.name ?? UNNAMED;

export const ROLE_LABEL: Record<string, string> = { admin: "Administrator", member: "Member" };
export const roleLabel = (role: string): string => ROLE_LABEL[role] ?? role;

/** Organizations whose name contains the search text, ignoring case; all of them for a blank search. */
export function filterOrganizations(items: OrganizationItem[], search: string): OrganizationItem[] {
  const needle = search.trim().toLowerCase();
  return needle === "" ? items : items.filter((item) => organizationName(item).toLowerCase().includes(needle));
}

export const NAME_MIN = 2;
export const NAME_MAX = 100;

/** Why a new organization's name will not do, or null. The server checks the same, and also refuses a name that is taken. */
export function nameProblem(text: string): string | null {
  const clean = text.trim().replace(/\s+/g, " ");
  if (clean.length < NAME_MIN) return `The name needs at least ${NAME_MIN} characters.`;
  if (clean.length > NAME_MAX) return `The name can have at most ${NAME_MAX} characters.`;
  return null;
}

/** How many of the people are administrators (an organization must keep at least one). */
export const adminCount = (people: Member[]): number => people.filter((person) => person.role === "admin").length;

/** "AL" for "Acme Ltd": up to two initials, for the tile beside a name. */
export function initialsOf(text: string): string {
  const words = text.trim().split(/[\s._@-]+/).filter(Boolean);
  const letters = words.length > 1 ? words[0][0] + words[1][0] : (words[0] ?? "?").slice(0, 2);
  return letters.toUpperCase();
}

/** "Created 4 Nov 2026", or nothing when WorkOS gave no date. Dates are shown in UTC so everyone sees the same day. */
export function createdLabel(iso: string | null | undefined): string | null {
  if (!iso) return null;
  const when = new Date(iso);
  if (Number.isNaN(when.getTime())) return null;
  return `Created ${when.toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric", timeZone: "UTC" })}`;
}

export const DOMAIN_STATE_LABEL = { verified: "Verified", pending: "Pending", failed: "Failed" } as const;

/** A person on the create form: invited by e-mail (they may have no account yet) or an existing account added straight in. */
export type PersonToAdd = { email: string; role: string; kind: "invite" | "existing"; name?: string };
export type Account = { email: string; name: string };
export type AddResult = { email: string; role: string; status: "added" | "already_member" | "no_account" | "failed"; detail: string };
export type AddResponse = { results: AddResult[]; added: number };
