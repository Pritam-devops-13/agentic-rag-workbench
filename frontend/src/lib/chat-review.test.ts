import { describe, expect, it } from "vitest";

import { ApiError } from "@/lib/api";
import { formatDateTime } from "@/lib/format";

import {
  PAGE_SIZE,
  agentsText,
  answersText,
  describeReviewError,
  logScopeText,
  mergePeople,
  messagesText,
  minePath,
  noticeText,
  openedAsText,
  orgChatPath,
  orgChatsPath,
  orgReviewsPath,
  peopleOf,
  personLabel,
  queryString,
  rangeText,
  reviewerText,
  turnsShownText,
  whenText,
  workspaceChatPath,
  workspaceChatsPath,
  workspaceNameMap,
  workspaceReviewsPath
} from "./chat-review";

describe("paths", () => {
  it("builds a query with only the parameters that have a value", () => {
    expect(queryString({ a: 1, b: "", c: null, d: undefined, e: "x y" })).toBe("?a=1&e=x+y");
    expect(queryString({})).toBe("");
  });

  it("builds the member's own list", () => {
    expect(minePath()).toBe(`/chat-reviews/mine?limit=${PAGE_SIZE}&offset=0`);
    expect(minePath(50, 10)).toBe("/chat-reviews/mine?limit=10&offset=50");
  });

  it("builds the workspace owner's calls, with the member only when chosen", () => {
    expect(workspaceChatsPath("p 1")).toBe(`/projects/p%201/agent-chats?limit=${PAGE_SIZE}&offset=0`);
    expect(workspaceChatsPath("p1", { member: "u2", offset: 25 })).toBe(`/projects/p1/agent-chats?member=u2&limit=${PAGE_SIZE}&offset=25`);
    expect(workspaceChatPath("p1", "c/1")).toBe("/projects/p1/agent-chats/c%2F1");
    expect(workspaceReviewsPath("p1", { offset: 25 })).toBe(`/projects/p1/agent-chat-reviews?limit=${PAGE_SIZE}&offset=25`);
  });

  it("builds the administrator's calls", () => {
    expect(orgChatsPath()).toBe(`/org/chats?limit=${PAGE_SIZE}&offset=0`);
    expect(orgChatsPath({ member: "u2", offset: 25 })).toBe(`/org/chats?member=u2&limit=${PAGE_SIZE}&offset=25`);
    expect(orgChatPath("c1")).toBe("/org/chats/c1");
    expect(orgReviewsPath({ member: "u2" })).toBe(`/org/chat-reviews?member=u2&limit=${PAGE_SIZE}&offset=0`);
    expect(orgReviewsPath({ project: "p1" })).toContain("project=p1");
  });
});

describe("noticeText", () => {
  it("is the text when the notice is on", () => {
    expect(noticeText({ enabled: true, text: " Administrators may read chats. " })).toBe("Administrators may read chats.");
  });

  it("is null when it is off, empty, or not the shape the server sends", () => {
    expect(noticeText({ enabled: false, text: "Hidden" })).toBeNull();
    expect(noticeText({ enabled: true, text: "   " })).toBeNull();
    expect(noticeText({ enabled: true })).toBeNull();
    expect(noticeText({ items: [], next_cursor: null })).toBeNull();
    expect(noticeText(null)).toBeNull();
    expect(noticeText("text")).toBeNull();
    expect(noticeText(undefined)).toBeNull();
  });
});

describe("words", () => {
  it("names a person by name and address, either, or id", () => {
    expect(personLabel("Ada", "ada@example.com", "u1")).toBe("Ada (ada@example.com)");
    expect(personLabel("Ada", null, "u1")).toBe("Ada");
    expect(personLabel(null, " ada@example.com ", "u1")).toBe("ada@example.com");
    expect(personLabel("  ", null, "u1")).toBe("u1");
  });

  it("names the reviewer by name, then address, then id", () => {
    expect(reviewerText({ reviewer_name: "Grace", reviewer_email: "g@example.com", reviewer_id: "u9" })).toBe("Grace");
    expect(reviewerText({ reviewer_name: null, reviewer_email: "g@example.com", reviewer_id: "u9" })).toBe("g@example.com");
    expect(reviewerText({ reviewer_name: null, reviewer_email: null, reviewer_id: "u9" })).toBe("u9");
  });

  it("counts in words", () => {
    expect(turnsShownText(1)).toBe("1 answer shown");
    expect(turnsShownText(3)).toBe("3 answers shown");
    expect(answersText(1)).toBe("1 answer");
    expect(messagesText(2)).toBe("2 messages");
    expect(messagesText(1)).toBe("1 message");
  });

  it("says how an opening was made: an administrator, or the owner of a workspace by name when it is known", () => {
    const names = workspaceNameMap([{ id: "p1", name: "Finance" }]);
    expect(openedAsText({ project_id: null }, names)).toBe("administrator");
    expect(openedAsText({ project_id: "p1" }, names)).toBe("owner of Finance");
    expect(openedAsText({ project_id: "p2" }, names)).toBe("owner of a workspace");
  });

  it("says where the administrator's log has it: organization-wide, or the workspace", () => {
    const names = { p1: "Finance" };
    expect(logScopeText({ project_id: null }, names)).toBe("organization-wide");
    expect(logScopeText({ project_id: "p1" }, names)).toBe("Finance");
    expect(logScopeText({ project_id: "p7" }, names)).toBe("p7");
  });

  it("lists agents in a sentence", () => {
    expect(agentsText([])).toBe("No agent");
    expect(agentsText(["triage"])).toBe("triage");
    expect(agentsText(["triage", "billing"])).toBe("triage and billing");
    expect(agentsText(["a", "b", "c"])).toBe("a, b and c");
  });

  it("says which rows a page shows, and when", () => {
    expect(rangeText(25, 25)).toBe("26 to 50");
    expect(rangeText(0, 0)).toBe("");
    expect(whenText("2026-11-02T09:00:00Z")).toBe(formatDateTime("2026-11-02T09:00:00Z"));
    expect(whenText(null)).toBe("");
  });
});

describe("people for the member filter", () => {
  const row = (id: string, name: string | null, email: string | null = null) => ({ member_id: id, member_name: name, member_email: email });

  it("lists each person once, by name", () => {
    expect(peopleOf([row("u2", "Bob"), row("u1", "Ada", "ada@example.com"), row("u2", "Bob")])).toEqual([{ id: "u1", label: "Ada (ada@example.com)" }, { id: "u2", label: "Bob" }]);
  });

  it("keeps who was known and returns the same array when nobody is new", () => {
    const known = peopleOf([row("u1", "Ada"), row("u2", "Bob")]);
    expect(mergePeople(known, [row("u2", "Bob")])).toBe(known);
    expect(mergePeople(known, [row("u3", "Cara")]).map((person) => person.id)).toEqual(["u1", "u2", "u3"]);
  });
});

describe("describeReviewError", () => {
  const err = (status: number, message = "server words") => new ApiError(message, status);

  it("says who may do it on a 403", () => {
    expect(describeReviewError(err(403), "workspace-list")).toMatchObject({ kind: "forbidden", message: expect.stringMatching(/owner of this workspace/) });
    expect(describeReviewError(err(403), "org-list")).toMatchObject({ kind: "forbidden", message: expect.stringMatching(/administrator/) });
  });

  it("says there is nothing to show when a chat is not found, and that nothing was shown when it is unavailable", () => {
    expect(describeReviewError(err(404), "workspace-open")).toMatchObject({ kind: "not_found", message: expect.stringMatching(/nothing to show/i) });
    expect(describeReviewError(err(503), "org-open")).toMatchObject({ kind: "unavailable", message: expect.stringMatching(/nothing was shown/i) });
  });

  it("does not repeat a server's internals on a 500, and handles a lost connection", () => {
    expect(describeReviewError(err(500, "secret internals"), "mine").message).not.toMatch(/secret/);
    expect(describeReviewError(new Error("x"), "mine").kind).toBe("other");
    expect(describeReviewError(err(429), "org-log").kind).toBe("unavailable");
  });
});
