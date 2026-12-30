import { describe, expect, it } from "vitest";

import { MAX_INVITATIONS, addAddresses, buildRequest, isValidEmail, newRow, parseAddresses, pendingCount, rowProblems, sendableRows, summaryText, withoutSent, type Invitation } from "./invitations";

const row = (email: string, role = "member") => newRow(role, email);

describe("isValidEmail", () => {
  it.each(["a@b.io", "Ada.Lovelace@Example.COM", "  a@b.io  ", "a+tag@sub.example.org"])("accepts %s", (value) => expect(isValidEmail(value)).toBe(true));
  it.each(["", "   ", "a@b", "a@@b.io", "a@b@c.io", "@b.io", "a@.io", "a@b.", "a b@c.io", "a,b@c.io", "a@b.io, c@d.io", "plain"])("rejects %j", (value) => expect(isValidEmail(value)).toBe(false));
});

describe("parseAddresses", () => {
  it("splits on commas, semicolons, spaces and new lines", () => {
    expect(parseAddresses("a@x.io, b@x.io")).toEqual(["a@x.io", "b@x.io"]);
    expect(parseAddresses("a@x.io;b@x.io c@x.io\nd@x.io\r\n\te@x.io")).toEqual(["a@x.io", "b@x.io", "c@x.io", "d@x.io", "e@x.io"]);
  });
  it("trims, lower-cases and keeps each address once, in the order met", () => {
    expect(parseAddresses("  B@X.io ,a@x.io,, b@x.IO ;")).toEqual(["b@x.io", "a@x.io"]);
  });
  it("returns nothing for empty text, and keeps what is not an address so it can be flagged", () => {
    expect(parseAddresses(" \n ,; ")).toEqual([]);
    expect(parseAddresses("a@b, c@d.io")).toEqual(["a@b", "c@d.io"]);
  });
});

describe("rowProblems", () => {
  it("flags an invalid address, but not a blank row", () => {
    const rows = [row("a@b"), row(""), row("ok@x.io")];
    expect(rowProblems(rows)).toEqual({ [rows[0].id]: "invalid" });
  });
  it("flags the second and later copies of an address, ignoring case and spaces", () => {
    const rows = [row("a@x.io"), row(" A@X.io "), row("a@x.io", "admin"), row("b@x.io")];
    expect(rowProblems(rows)).toEqual({ [rows[1].id]: "duplicate", [rows[2].id]: "duplicate" });
  });
});

describe("sendableRows and buildRequest", () => {
  it("send the valid, non-repeated rows with each row's own role, lower-cased and trimmed", () => {
    const rows = [row(" A@x.io ", "admin"), row("b@x.io"), row("bad"), row(""), row("a@X.io")];
    expect(sendableRows(rows).map((r) => r.id)).toEqual([rows[0].id, rows[1].id]);
    expect(buildRequest(rows)).toEqual({ invitations: [{ email: "a@x.io", role: "admin" }, { email: "b@x.io", role: "member" }] });
  });
  it("send nothing when no row is valid", () => {
    expect(buildRequest([row(""), row("nope")]).invitations).toEqual([]);
  });
});

describe("addAddresses", () => {
  it("adds a row per distinct address (a repeat inside the paste counts once) with the chosen role, replacing blank rows; each row keeps its own role", () => {
    const start = [newRow("member")];
    const out = addAddresses(start, "a@x.io, b@x.io, A@x.io", "admin");
    expect(out.rows.map((r) => [r.email, r.role])).toEqual([["a@x.io", "admin"], ["b@x.io", "admin"]]);
    expect(out).toMatchObject({ added: 2, alreadyThere: 0, overflow: 0 });
    const edited = out.rows.map((r, n) => (n === 0 ? { ...r, role: "member" } : r));
    expect(edited.map((r) => r.role)).toEqual(["member", "admin"]);
  });
  it("skips addresses already in the list and keeps the existing rows first", () => {
    const rows = [row("a@x.io"), row("")];
    const out = addAddresses(rows, "A@x.io b@x.io", "member");
    expect(out.rows.map((r) => r.email)).toEqual(["a@x.io", "b@x.io"]);
    expect(out).toMatchObject({ added: 1, alreadyThere: 1 });
  });
  it("shows the problem of a pasted address that is not one, at once", () => {
    const out = addAddresses([newRow()], "a@b", "member");
    expect(out.rows[0].touched).toBe(true);
    expect(rowProblems(out.rows)[out.rows[0].id]).toBe("invalid");
  });
  it("stops at the limit and says how many did not fit", () => {
    const pasted = Array.from({ length: 55 }, (_, n) => `p${n}@x.io`).join(" ");
    const out = addAddresses([newRow()], pasted, "member");
    expect(out.rows).toHaveLength(MAX_INVITATIONS);
    expect(out).toMatchObject({ added: 50, overflow: 5 });
    expect(addAddresses(out.rows, "more@x.io", "member")).toMatchObject({ added: 0, overflow: 1 });
  });
  it("leaves one blank row when nothing was pasted", () => {
    const out = addAddresses([newRow()], "  ", "admin");
    expect(out.rows).toHaveLength(1);
    expect(out.rows[0]).toMatchObject({ email: "", role: "admin" });
  });
});

describe("answers", () => {
  const results = (statuses: string[]) => statuses.map((status, n) => ({ email: `p${n}@x.io`, role: "member", status: status as "sent", detail: "", invitation_id: null }));
  it("says how many were sent", () => {
    expect(summaryText({ sent: 3, results: results(["sent", "sent", "sent", "failed", "duplicate"]) })).toBe("3 of 5 invitations sent");
    expect(summaryText({ sent: 1, results: results(["sent"]) })).toBe("1 of 1 invitation sent");
  });
  it("takes the sent addresses out of the form and keeps the rest", () => {
    const rows = [row("p0@x.io"), row("p1@x.io"), row("P2@x.io"), row("typo")];
    const left = withoutSent(rows, results(["sent", "failed", "sent"]));
    expect(left.map((r) => r.email)).toEqual(["p1@x.io", "typo"]);
  });
  it("leaves a blank row when everything was sent", () => {
    const left = withoutSent([row("p0@x.io")], results(["sent"]));
    expect(left).toHaveLength(1);
    expect(left[0].email).toBe("");
  });
});

describe("pendingCount", () => {
  it("counts only the pending ones", () => {
    const make = (state: Invitation["state"]): Invitation => ({ id: state, email: "a@x.io", role: null, state, expires_at: "", created_at: "", invited_by: null });
    expect(pendingCount([make("pending"), make("expired"), make("pending")])).toBe(2);
  });
});
