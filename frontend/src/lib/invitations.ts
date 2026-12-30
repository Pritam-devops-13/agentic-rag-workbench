/** Inviting people: the rows of the form, how pasted addresses become rows, the checks that mirror the server's, and the
 *  shapes of the invitation calls. Pure; the server has the last word on every address. */

export const MAX_INVITATIONS = 50;
export const DEFAULT_ROLE = "member";

export type InviteRow = { id: string; email: string; role: string; /** Whether to show this row's problem yet (after the person left the field, or for pasted addresses). */ touched: boolean };

let counter = 0;
/** A new row. The id only keys the row on screen. */
export function newRow(role: string = DEFAULT_ROLE, email = "", touched = false): InviteRow {
  counter += 1;
  return { id: `invite-row-${counter}`, email, role, touched };
}

export const normalizeEmail = (value: string): string => value.trim().toLowerCase();

/** The server's rule: not empty, one "@", a dot after it, no spaces or commas. */
export function isValidEmail(value: string): boolean {
  const email = normalizeEmail(value);
  if (!email || /[\s,;]/.test(email)) return false;
  const parts = email.split("@");
  if (parts.length !== 2 || !parts[0]) return false;
  const domain = parts[1];
  return domain.includes(".") && !domain.startsWith(".") && !domain.endsWith(".");
}

export const isBlank = (row: InviteRow): boolean => row.email.trim() === "";

export type RowProblem = "invalid" | "duplicate";
export const PROBLEM_TEXT: Record<RowProblem, string> = { invalid: "Enter a valid email address.", duplicate: "This address is already in the list." };

/** What is wrong with each row that has something in it. A blank row is not a problem, it is just left out. A repeated
 *  address is flagged on its second and later rows, so one of them is still sent. */
export function rowProblems(rows: InviteRow[]): Record<string, RowProblem> {
  const seen = new Set<string>();
  const problems: Record<string, RowProblem> = {};
  for (const row of rows) {
    if (isBlank(row)) continue;
    if (!isValidEmail(row.email)) { problems[row.id] = "invalid"; continue; }
    const email = normalizeEmail(row.email);
    if (seen.has(email)) problems[row.id] = "duplicate";
    else seen.add(email);
  }
  return problems;
}

/** The rows that would be sent: filled in, valid, and not a repeat. */
export const sendableRows = (rows: InviteRow[]): InviteRow[] => {
  const problems = rowProblems(rows);
  return rows.filter((row) => !isBlank(row) && !problems[row.id]);
};

export type InviteRequest = { invitations: Array<{ email: string; role: string }> };
export const buildRequest = (rows: InviteRow[]): InviteRequest => ({ invitations: sendableRows(rows).map((row) => ({ email: normalizeEmail(row.email), role: row.role })) });

/** Addresses in pasted text: separated by commas, semicolons, spaces or new lines; lower-cased, each once, in the order met. */
export function parseAddresses(text: string): string[] {
  const found: string[] = [];
  for (const piece of text.split(/[\s,;]+/)) {
    const email = normalizeEmail(piece);
    if (email && !found.includes(email)) found.push(email);
  }
  return found;
}

export type PasteOutcome = { rows: InviteRow[]; added: number; alreadyThere: number; overflow: number };

/** Add a row for each pasted address that is not in the list yet, all with `role` (each row's role can be changed after).
 *  Blank rows make room first. Past the limit the rest are not added. Pasted rows show their problems straight away. */
export function addAddresses(rows: InviteRow[], text: string, role: string): PasteOutcome {
  const kept = rows.filter((row) => !isBlank(row));
  const present = new Set(kept.map((row) => normalizeEmail(row.email)));
  const fresh = parseAddresses(text).filter((email) => !present.has(email));
  const alreadyThere = parseAddresses(text).length - fresh.length;
  const room = Math.max(0, MAX_INVITATIONS - kept.length);
  const taken = fresh.slice(0, room);
  const next = [...kept, ...taken.map((email) => newRow(role, email, true))];
  return { rows: next.length ? next : [newRow(role)], added: taken.length, alreadyThere, overflow: fresh.length - taken.length };
}

// ---- Answers ----------------------------------------------------------------------------------------------------------

export type InviteStatus = "sent" | "added" | "already_member" | "already_invited" | "duplicate" | "no_account" | "failed";
export type InviteResult = { email: string; role: string; status: InviteStatus; detail: string; invitation_id: string | null };
export type InviteResponse = { results: InviteResult[]; sent: number };

export const STATUS_LABELS: Record<InviteStatus, string> = { sent: "Sent", added: "Added", already_member: "Already a member", already_invited: "Already invited", duplicate: "Duplicate", no_account: "No account yet", failed: "Failed" };

/** "3 of 5 invitations sent". */
export const summaryText = (response: InviteResponse): string => `${response.sent} of ${response.results.length} ${response.results.length === 1 ? "invitation" : "invitations"} sent`;

/** The form after an answer: addresses that were sent are gone, everything else stays so it can be fixed and tried again. */
export function withoutSent(rows: InviteRow[], results: InviteResult[]): InviteRow[] {
  const sent = new Set(results.filter((result) => result.status === "sent").map((result) => normalizeEmail(result.email)));
  const left = rows.filter((row) => !sent.has(normalizeEmail(row.email)));
  return left.length ? left : [newRow()];
}

// ---- Open invitations ---------------------------------------------------------------------------------------------------

export type Invitation = { id: string; email: string; role: string | null; state: "pending" | "expired"; expires_at: string; created_at: string; invited_by: string | null };

export const pendingCount = (invitations: Invitation[]): number => invitations.filter((invitation) => invitation.state === "pending").length;
