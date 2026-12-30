import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "@/lib/api";
import type { OrgGroup, OrgMember, SharedWith, SharedWithGroup } from "@/lib/types";

import { SharePanel } from "./share-panel";

const apiRequest = vi.fn();
vi.mock("@/lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api")>()),
  apiRequest: (...args: unknown[]) => apiRequest(...args)
}));

const PEOPLE: OrgMember[] = [
  { user_id: "alice", name: "Alice Ng", email: "alice@example.com", role: null },
  { user_id: "bob", name: "Bob Roy", email: "bob@example.com", role: null },
  { user_id: "cara", name: "Cara Lee", email: "cara@example.com", role: null }
];

const ORG_GROUPS: OrgGroup[] = [
  { id: "group_fin", name: "Finance", description: "" },
  { id: "group_leg", name: "Legal", description: "" }
];

let shared: SharedWith[];
let sharedGroups: SharedWithGroup[];
const sent: Array<[string, RequestInit | undefined]> = [];

function serve(overrides: (path: string, init?: RequestInit) => unknown = () => undefined) {
  apiRequest.mockImplementation(async (path: string, init?: RequestInit) => {
    const custom = overrides(path, init);
    if (custom !== undefined) return custom;
    if (init?.method) {
      sent.push([path, init]);
      return undefined;
    }
    if (path === "/org/members") return PEOPLE;
    if (path === "/org/groups") return ORG_GROUPS;
    if (path.endsWith("/groups")) return sharedGroups;
    return shared;
  });
}

beforeEach(() => {
  apiRequest.mockReset();
  sent.length = 0;
  shared = [{ user_id: "bob", name: "Bob Roy", email: "bob@example.com", role: "viewer" }];
  sharedGroups = [{ group_id: "group_fin", name: "Finance", role: "viewer" }];
});
afterEach(cleanup);

const BASE = "/conversations/c1/members";

describe("SharePanel", () => {
  it("lists who it is shared with and offers only people who do not have it yet", async () => {
    serve();
    render(<SharePanel conversationId="c1" ownerId="alice" />);
    expect(await screen.findByText("Bob Roy")).toBeInTheDocument();
    const options = within(screen.getByLabelText("Add a person")).getAllByRole("option").map((o) => o.textContent);
    expect(options.join("|")).toContain("Cara Lee");
    expect(options.join("|")).not.toContain("Alice Ng"); // the owner
    expect(options.join("|")).not.toContain("Bob Roy"); // already has it
  });

  it("shares with the chosen person at the chosen access", async () => {
    serve();
    render(<SharePanel conversationId="c1" ownerId="alice" />);
    await screen.findByText("Bob Roy");
    fireEvent.change(screen.getByLabelText("Add a person"), { target: { value: "cara" } });
    fireEvent.change(screen.getByLabelText("Access"), { target: { value: "editor" } });
    fireEvent.click(screen.getByRole("button", { name: "Share" }));
    await waitFor(() => expect(sent).toHaveLength(1));
    expect(sent[0][0]).toBe(BASE);
    expect(JSON.parse(String(sent[0][1]?.body))).toEqual({ user_id: "cara", role: "editor" });
  });

  it("cannot share until someone is chosen", async () => {
    serve();
    render(<SharePanel conversationId="c1" ownerId="alice" />);
    await screen.findByText("Bob Roy");
    expect(screen.getByRole("button", { name: "Share" })).toBeDisabled();
  });

  it("changes a person's access by sharing again with the other role", async () => {
    serve();
    render(<SharePanel conversationId="c1" ownerId="alice" />);
    await screen.findByText("Bob Roy");
    fireEvent.change(screen.getByLabelText("Access for Bob Roy"), { target: { value: "editor" } });
    await waitFor(() => expect(sent).toHaveLength(1));
    expect(JSON.parse(String(sent[0][1]?.body))).toEqual({ user_id: "bob", role: "editor" });
  });

  it("removes a person and says they can no longer open it", async () => {
    serve((path, init) => {
      if (init?.method === "DELETE") {
        shared = [];
        sent.push([path, init]);
        return null;
      }
    });
    render(<SharePanel conversationId="c1" ownerId="alice" />);
    await screen.findByText("Bob Roy");
    fireEvent.click(screen.getByRole("button", { name: "Remove Bob Roy" }));
    expect(await screen.findByText(/Bob Roy can no longer open this conversation/)).toBeInTheDocument();
    expect(sent[0][0]).toBe(`${BASE}/bob`);
    expect(await screen.findByText("Not shared with anyone yet.")).toBeInTheDocument();
  });

  it("shows the reason when the server refuses a share", async () => {
    serve((_path, init) => {
      if (init?.method === "POST") throw new ApiError("A conversation can be shared with at most 20 people.", 409);
    });
    render(<SharePanel conversationId="c1" ownerId="alice" />);
    await screen.findByText("Bob Roy");
    fireEvent.change(screen.getByLabelText("Add a person"), { target: { value: "cara" } });
    fireEvent.click(screen.getByRole("button", { name: "Share" }));
    expect(await screen.findByText(/at most 20 people/)).toBeInTheDocument();
  });

  it("says sharing is off when the server says so", async () => {
    apiRequest.mockRejectedValue(new ApiError("Sharing conversations is not enabled on this deployment.", 503));
    render(<SharePanel conversationId="c1" ownerId="alice" />);
    expect(await screen.findByText(/not turned on for this workspace/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Share" })).toBeNull();
  });

  it("warns that a guest sees later messages too", async () => {
    serve();
    render(<SharePanel conversationId="c1" ownerId="alice" />);
    expect(await screen.findByText(/including messages added later/)).toBeInTheDocument();
  });

  describe("groups", () => {
    it("lists the groups it is shared with and offers only the others", async () => {
      serve();
      render(<SharePanel conversationId="c1" ownerId="alice" />);
      const groups = await screen.findByLabelText("Groups");
      expect(within(groups).getByText("Finance")).toBeInTheDocument();
      const options = within(screen.getByLabelText("Add a group")).getAllByRole("option").map((o) => o.textContent);
      expect(options).toEqual(["Choose a group", "Legal"]);
    });

    it("shares with the chosen group at the chosen access", async () => {
      serve();
      render(<SharePanel conversationId="c1" ownerId="alice" />);
      await screen.findByLabelText("Groups");
      fireEvent.change(screen.getByLabelText("Add a group"), { target: { value: "group_leg" } });
      fireEvent.change(screen.getByLabelText("Group access"), { target: { value: "editor" } });
      fireEvent.click(screen.getByRole("button", { name: "Share with group" }));
      await waitFor(() => expect(sent).toHaveLength(1));
      expect(sent[0][0]).toBe("/conversations/c1/groups");
      expect(JSON.parse(String(sent[0][1]?.body))).toEqual({ group_id: "group_leg", role: "editor" });
    });

    it("cannot share with a group until one is chosen", async () => {
      serve();
      render(<SharePanel conversationId="c1" ownerId="alice" />);
      await screen.findByLabelText("Groups");
      expect(screen.getByRole("button", { name: "Share with group" })).toBeDisabled();
    });

    it("changes a group's access by sharing again with the other role", async () => {
      serve();
      render(<SharePanel conversationId="c1" ownerId="alice" />);
      await screen.findByLabelText("Groups");
      fireEvent.change(screen.getByLabelText("Access for group Finance"), { target: { value: "editor" } });
      await waitFor(() => expect(sent).toHaveLength(1));
      expect(JSON.parse(String(sent[0][1]?.body))).toEqual({ group_id: "group_fin", role: "editor" });
    });

    it("removes a group and says whose access that does not touch", async () => {
      serve((path, init) => {
        if (init?.method === "DELETE") {
          sharedGroups = [];
          sent.push([path, init]);
          return null;
        }
      });
      render(<SharePanel conversationId="c1" ownerId="alice" />);
      await screen.findByLabelText("Groups");
      fireEvent.click(screen.getByRole("button", { name: "Remove group Finance" }));
      expect(await screen.findByText(/Finance can no longer open this conversation, unless its members were also shared with one by one/)).toBeInTheDocument();
      expect(sent[0][0]).toBe("/conversations/c1/groups/group_fin");
      expect(await screen.findByText("Not shared with any group.")).toBeInTheDocument();
    });

    it("shows the reason when the server refuses a group share", async () => {
      serve((_path, init) => {
        if (init?.method === "POST") throw new ApiError("A conversation can be shared with at most 20 people and groups.", 409);
      });
      render(<SharePanel conversationId="c1" ownerId="alice" />);
      await screen.findByLabelText("Groups");
      fireEvent.change(screen.getByLabelText("Add a group"), { target: { value: "group_leg" } });
      fireEvent.click(screen.getByRole("button", { name: "Share with group" }));
      expect(await screen.findByText(/at most 20 people and groups/)).toBeInTheDocument();
    });

    it("hides the groups section, and keeps sharing with people, when groups are not available", async () => {
      serve((path) => {
        if (path === "/org/groups") throw new ApiError("Groups need WorkOS authentication.", 503);
      });
      render(<SharePanel conversationId="c1" ownerId="alice" />);
      expect(await screen.findByText("Bob Roy")).toBeInTheDocument();
      expect(screen.queryByLabelText("Groups")).not.toBeInTheDocument();
      expect(screen.getByRole("button", { name: "Share" })).toBeInTheDocument();
    });

    it("says so when the organization has no groups yet", async () => {
      serve((path) => (path === "/org/groups" ? [] : undefined));
      sharedGroups = [];
      render(<SharePanel conversationId="c1" ownerId="alice" />);
      await screen.findByLabelText("Groups");
      expect(within(screen.getByLabelText("Add a group")).getByText("Your organization has no groups yet")).toBeInTheDocument();
    });
  });
});
