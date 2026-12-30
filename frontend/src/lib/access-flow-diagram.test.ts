import { describe, expect, it } from "vitest";

import {
  KINDS, PEOPLE, ROLE_IN, TABS, VIEW_H, VIEW_W,
  accessText, captionOf, connectionsOf, describe as describeNode, edgesFor, labelRect, nodeById, nodesFor, pillWidth, reachOf, seeText,
  type Rect, type TabId
} from "./access-flow-diagram";

const ids = (set: Set<string>) => [...set].sort();
const overlaps = (a: Rect, b: Rect) => a.x < b.x + b.w && b.x < a.x + a.w && a.y < b.y + b.h && b.y < a.y + a.h;
const tabs: TabId[] = ["a", "b"];
const CHATS = ["pritam-chats", "sam-chats", "lee-chats", "shared-chat"];

describe("the access flow data", () => {
  it("has two tabs for two workspaces, each with its own resources", () => {
    expect(TABS.map((tab) => `${tab.label} (${tab.sub})`)).toEqual(["Workspace A (Finance)", "Workspace B (Legal)"]);
    expect(nodesFor("a").filter((node) => node.id.startsWith("ws-")).map((node) => node.label)).toEqual(["Ledger agent", "Forecast agent", "Invoices", "Budget talk"]);
    expect(nodesFor("b").filter((node) => node.id.startsWith("ws-")).map((node) => node.label)).toEqual(["Contract agent", "Contracts", "Legal questions"]);
  });

  it("follows the reference tree: the organization has Personal chats and a Workspace, and a workspace has agents, collections and channels", () => {
    for (const tab of tabs) {
      const edges = edgesFor(tab);
      expect(edges.filter((edge) => edge.kind === "has").map((edge) => [edge.from, edge.to])).toEqual([["org", "chats"], ["org", "ws"]]);
      const kinds = new Set(nodesFor(tab).filter((node) => node.id.startsWith("ws-")).map((node) => node.kind));
      expect(kinds).toEqual(new Set(tab === "a" ? ["agent", "collection", "channel"] : ["agent", "collection", "channel"]));
      expect(edges.filter((edge) => edge.kind === "contains" && edge.from === "chats").map((edge) => edge.to)).toEqual(CHATS);
    }
  });

  it("has unique ids in each tab, and every edge joins nodes that exist", () => {
    for (const tab of tabs) {
      const nodes = nodesFor(tab);
      const edges = edgesFor(tab);
      expect(new Set(nodes.map((node) => node.id)).size).toBe(nodes.length);
      expect(new Set(edges.map((edge) => edge.id)).size).toBe(edges.length);
      for (const edge of edges) {
        expect(nodeById(edge.from, tab), edge.id).toBeTruthy();
        expect(nodeById(edge.to, tab), edge.id).toBeTruthy();
        expect(edge.points.length, edge.id).toBeGreaterThanOrEqual(2);
      }
    }
  });

  it("gives every kind a legend entry, including personal chats", () => {
    const kinds = new Set(KINDS.map((kind) => kind.id));
    expect(KINDS.map((kind) => kind.label)).toEqual(["Organization", "Workspace", "Agents", "Folders", "Channels", "Personal chats", "People", "Groups"]);
    for (const tab of tabs) for (const node of nodesFor(tab)) expect(kinds.has(node.kind === "chat" ? "conversation" : node.kind), node.id).toBe(true);
  });

  it("keeps every box inside the picture and a member inside the box of its group", () => {
    for (const tab of tabs) {
      for (const node of nodesFor(tab)) {
        expect(node.x).toBeGreaterThanOrEqual(0);
        expect(node.y).toBeGreaterThanOrEqual(0);
        expect(node.x + node.w).toBeLessThanOrEqual(VIEW_W);
        expect(node.y + node.h).toBeLessThanOrEqual(VIEW_H);
        if (node.member) {
          const group = nodeById(node.member, tab)!;
          expect(node.x).toBeGreaterThanOrEqual(group.x);
          expect(node.x + node.w).toBeLessThanOrEqual(group.x + group.w);
          expect(node.y).toBeGreaterThanOrEqual(group.y);
          expect(node.y + node.h).toBeLessThanOrEqual(group.y + group.h);
        }
      }
    }
  });

  it("draws every role pill clear of the other pills and of every box, in both tabs", () => {
    for (const tab of tabs) {
      const pills = edgesFor(tab).flatMap((edge) => { const pill = labelRect(edge); return pill ? [{ id: edge.id, pill }] : []; });
      expect(pills.length).toBe(6);
      pills.forEach(({ id, pill }) => {
        expect(pill.w).toBe(pillWidth(pill.text));
        expect(pill.x, id).toBeGreaterThanOrEqual(0);
        expect(pill.x + pill.w, id).toBeLessThanOrEqual(VIEW_W);
        pills.filter((other) => other.id !== id).forEach((other) => expect(overlaps(pill, other.pill), `${tab}: ${id} / ${other.id}`).toBe(false));
        nodesFor(tab).forEach((node) => expect(overlaps(pill, node), `${tab}: ${id} / ${node.id}`).toBe(false));
      });
    }
  });

  it("says what each person reaches in Workspace A: Alex everything, Pritam and Sam the workspace, Lee none of it", () => {
    const resources = ["ws", "ws-1", "ws-2", "ws-3", "ws-4"];
    expect(ids(reachOf("alex", "a").nodes)).toEqual(ids(new Set(["alex", "org", "chats", ...CHATS, ...resources])));
    expect(ids(reachOf("pritam", "a").nodes)).toEqual(ids(new Set(["pritam", "finance-team", "chats", "pritam-chats", "shared-chat", ...resources])));
    expect(ids(reachOf("sam", "a").nodes)).toEqual(ids(new Set(["sam", "finance-team", "chats", "sam-chats", "shared-chat", ...resources])));
    expect(ids(reachOf("lee", "a").nodes)).toEqual(ids(new Set(["lee", "chats", "lee-chats"])));
  });

  it("says what each person reaches in Workspace B: Alex everything, Pritam a Member, Lee the Owner, Sam nothing of it", () => {
    const resources = ["ws", "ws-1", "ws-2", "ws-3"];
    expect(ids(reachOf("alex", "b").nodes)).toEqual(ids(new Set(["alex", "org", "chats", ...CHATS, ...resources])));
    expect(ids(reachOf("pritam", "b").nodes)).toEqual(ids(new Set(["pritam", "chats", "pritam-chats", "shared-chat", ...resources])));
    expect(ids(reachOf("lee", "b").nodes)).toEqual(ids(new Set(["lee", "chats", "lee-chats", ...resources])));
    expect(ids(reachOf("sam", "b").nodes)).toEqual(ids(new Set(["sam", "chats", "sam-chats", "shared-chat"])));
    expect(reachOf("sam", "b").nodes.has("finance-team")).toBe(false);
  });

  it("keeps personal chats private: nobody reaches another person's chats, except the administrator, who reads them through a logged line", () => {
    for (const tab of tabs) {
      expect(reachOf("pritam", tab).nodes.has("sam-chats")).toBe(false);
      expect(reachOf("sam", tab).nodes.has("pritam-chats")).toBe(false);
      expect(reachOf("lee", tab).nodes.has("pritam-chats")).toBe(false);
      for (const chat of CHATS) expect(reachOf("alex", tab).nodes.has(chat), chat).toBe(true);
      expect(reachOf("alex", tab).edges.has("alex-chats")).toBe(true);
      expect(reachOf("pritam", tab).edges.has("alex-chats")).toBe(false);
    }
    const reads = edgesFor("a").find((edge) => edge.id === "alex-chats")!;
    expect(reads.kind).toBe("reads");
    expect(reads.label).toBe("reads, always logged");
    expect(nodeById("shared-chat")!.sharedWith).toEqual(["sam"]);
  });

  it("follows the role lines a person gets in each tab", () => {
    expect(reachOf("sam", "a").edges.has("team-ws")).toBe(true);
    expect(reachOf("sam", "a").edges.has("pritam-ws")).toBe(false);
    expect(reachOf("pritam", "a").edges.has("pritam-ws")).toBe(true);
    expect(reachOf("pritam", "a").edges.has("team-ws")).toBe(true);
    expect(edgesFor("a").find((edge) => edge.id === "pritam-ws")!.label).toBe("Owner");
    expect(edgesFor("b").find((edge) => edge.id === "pritam-ws")!.label).toBe("Member");
    expect(edgesFor("b").some((edge) => edge.id === "team-ws")).toBe(false);
    expect(reachOf("lee", "b").edges.has("lee-ws")).toBe(true);
    expect(reachOf("alex", "b").edges.has("alex-org")).toBe(true);
  });

  it("lists the same person with different access in each workspace", () => {
    expect(accessText("pritam")).toBe("Pritam: Owner in A · Member in B");
    expect(accessText("sam")).toBe("Sam: Member in A · No access in B");
    expect(accessText("lee")).toBe("Lee: No access in A · Owner in B");
    expect(accessText("alex")).toBe("Alex: Administrator in both");
    expect(PEOPLE.map((person) => person.id)).toEqual(["alex", "pritam", "sam", "lee"]);
    expect(ROLE_IN.pritam).toEqual({ a: "Owner", b: "Member" });
  });

  it("writes the can-see and cannot-see sentences from the data, for the tab shown", () => {
    expect(seeText("pritam", "a")).toBe("Can see: Workspace A (Finance) and everything inside it, plus their own chats and a chat shared with them.");
    expect(seeText("lee", "a")).toBe("Can see: their own chats. Cannot see: Workspace A (Finance).");
    expect(seeText("lee", "b")).toBe("Can see: Workspace B (Legal) and everything inside it, plus their own chats.");
    expect(seeText("alex", "a")).toMatch(/^Can see: Workspace A \(Finance\) and everything inside it, Workspace B \(Legal\), and every personal chat \(each reading is logged\)\.$/);
    expect(describeNode(nodeById("pritam", "a")!, "a")).toMatch(/Workspace A: Owner\./);
    expect(describeNode(nodeById("pritam", "b")!, "b")).toMatch(/Workspace B: Member\./);
    expect(describeNode(nodeById("sam", "b")!, "b")).toMatch(/Workspace B: no role\./);
  });

  it("has a caption for every person in every tab, and the example for Pritam", () => {
    for (const person of PEOPLE) for (const tab of tabs) expect(captionOf(person.id, tab), `${person.id} ${tab}`).toMatch(/\.$/);
    expect(captionOf("pritam", "a")).toBe("Pritam is an Owner of Workspace A, so Pritam manages its agents, documents and channels. Pritam's chats stay private. Switch to Workspace B: there Pritam is only a Member.");
    expect(captionOf("alex", "b")).toMatch(/every reading is logged/);
  });

  it("lists what a box is joined to in words", () => {
    const texts = connectionsOf("ws", "a").map((item) => item.text);
    expect(texts).toContain("Pritam: Owner");
    expect(texts).toContain("Finance team: Member");
    expect(texts).toContain("Contains Ledger agent");
    expect(texts).toContain("Belongs to Acme Corp");
    expect(connectionsOf("lee", "b").map((item) => item.text)).toContain("Owner on Workspace B");
    expect(connectionsOf("chats", "a").map((item) => item.text)).toContain("Alex can read these chats, and every reading is logged");
    expect(connectionsOf("sam", "a").map((item) => item.text)).toContain("In the group Finance team");
    expect(connectionsOf("finance-team", "a").map((item) => item.text)).toContain("Sam is in this group");
  });

  it("uses no technical wording anywhere", () => {
    const text = JSON.stringify({ a: [nodesFor("a"), edgesFor("a")], b: [nodesFor("b"), edgesFor("b")] });
    expect(text).not.toMatch(/tenant|MLflow|SeaweedFS|WorkOS|FGA|token|postgres/i);
  });
});
