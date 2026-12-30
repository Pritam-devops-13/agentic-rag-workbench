import { act, cleanup, renderHook, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "@/lib/api";
import { newRow, type InviteResponse, type Invitation } from "@/lib/invitations";

import { useOrgInvitations } from "./use-org-invitations";

const apiRequest = vi.fn();
vi.mock("@/lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api")>()),
  apiRequest: (...args: unknown[]) => apiRequest(...args)
}));

const ONE: Invitation = { id: "inv_1", email: "ann@acme.io", role: "member", state: "pending", expires_at: "2026-11-09T10:00:00Z", created_at: "2026-11-02T10:00:00Z", invited_by: "user_1" };
const TWO: Invitation = { ...ONE, id: "inv_2", email: "ben@acme.io", role: null, state: "expired" };
let list: Invitation[];
let onWrite: (path: string, init?: RequestInit) => unknown;

const reads = () => apiRequest.mock.calls.filter(([path, init]) => path === "/org/invitations" && !init);
const writes = () => apiRequest.mock.calls.filter(([, init]) => init);

async function ready() {
  const hook = renderHook(() => useOrgInvitations());
  await waitFor(() => expect(hook.result.current.loading).toBe(false));
  return hook;
}

beforeEach(() => {
  apiRequest.mockReset();
  list = [ONE, TWO];
  onWrite = () => undefined;
  apiRequest.mockImplementation(async (path: string, init?: RequestInit) => {
    if (path === "/org/invitations" && !init) return list;
    const result = onWrite(path, init);
    if (result instanceof Error) throw result;
    return result;
  });
});
afterEach(cleanup);

describe("useOrgInvitations", () => {
  it("lists the open invitations", async () => {
    const { result } = await ready();
    expect(result.current.invitations).toEqual([ONE, TWO]);
    expect(result.current.error).toBeNull();
  });

  it("says why when the list cannot be read, and treats an odd answer as empty", async () => {
    apiRequest.mockRejectedValue(new ApiError("Invitations need WorkOS authentication.", 503));
    const failed = await ready();
    expect(failed.result.current.error).toBe("Invitations need WorkOS authentication.");
    cleanup();
    apiRequest.mockReset();
    apiRequest.mockResolvedValue(undefined);
    const odd = await ready();
    expect(odd.result.current.invitations).toEqual([]);
  });

  describe("sending", () => {
    const rows = () => [newRow("admin", " Cy@Acme.io "), newRow("member", "bad"), newRow("member", ""), newRow("member", "dee@acme.io")];
    const answer: InviteResponse = { sent: 2, results: [
      { email: "cy@acme.io", role: "admin", status: "sent", detail: "Invitation sent.", invitation_id: "inv_3" },
      { email: "dee@acme.io", role: "member", status: "sent", detail: "Invitation sent.", invitation_id: "inv_4" }
    ] };

    it("posts only the valid rows, keeps the answer, and reads the list again", async () => {
      onWrite = () => answer;
      const { result } = await ready();
      let got: InviteResponse | null = null;
      await act(async () => { got = await result.current.send(rows()); });
      expect(got).toEqual(answer);
      expect(writes()).toEqual([["/org/invitations", { method: "POST", body: JSON.stringify({ invitations: [{ email: "cy@acme.io", role: "admin" }, { email: "dee@acme.io", role: "member" }] }) }]]);
      expect(result.current.response).toEqual(answer);
      expect(result.current.sending).toBe(false);
      expect(reads()).toHaveLength(2);
    });

    it("does not read the list again when nothing was sent", async () => {
      onWrite = () => ({ sent: 0, results: [{ email: "cy@acme.io", role: "admin", status: "already_member", detail: "Already a member.", invitation_id: null }] });
      const { result } = await ready();
      await act(async () => void (await result.current.send(rows())));
      expect(reads()).toHaveLength(1);
      expect(result.current.response?.sent).toBe(0);
    });

    it("shows the reason and no answer when the whole request is refused", async () => {
      onWrite = () => new ApiError("WorkOS is unavailable. Nothing was sent.", 503);
      const { result } = await ready();
      let got: InviteResponse | null = answer;
      await act(async () => { got = await result.current.send(rows()); });
      expect(got).toBeNull();
      expect(result.current.sendError).toBe("WorkOS is unavailable. Nothing was sent.");
      expect(result.current.response).toBeNull();
      expect(reads()).toHaveLength(1);
    });

    it("clears the earlier answer and error when sending again", async () => {
      onWrite = () => new ApiError("No.", 503);
      const { result } = await ready();
      await act(async () => void (await result.current.send(rows())));
      onWrite = () => answer;
      await act(async () => void (await result.current.send(rows())));
      expect(result.current.sendError).toBeNull();
      expect(result.current.response).toEqual(answer);
      act(() => result.current.dismissResponse());
      expect(result.current.response).toBeNull();
    });
  });

  it("resends, says so, and reads the list again keeping the rows meanwhile", async () => {
    let release: (value: Invitation[]) => void = () => undefined;
    const { result } = await ready();
    apiRequest.mockImplementation((path: string, init?: RequestInit) => {
      if (path === "/org/invitations" && !init) return new Promise<Invitation[]>((resolve) => { release = resolve; });
      return Promise.resolve(ONE);
    });
    let done: Promise<void> = Promise.resolve();
    act(() => { done = result.current.resend(ONE); });
    await waitFor(() => expect(apiRequest).toHaveBeenCalledWith("/org/invitations/inv_1/resend", { method: "POST" }));
    await waitFor(() => expect(result.current.busy).toBe("inv_1"));
    await waitFor(() => expect(apiRequest.mock.calls.filter(([, init]) => !init).length).toBeGreaterThan(1));
    expect(result.current.invitations).toEqual([ONE, TWO]); // still there while it reads
    expect(result.current.loading).toBe(false);
    await act(async () => { release([ONE]); await done; });
    expect(result.current.invitations).toEqual([ONE]);
    expect(result.current.busy).toBeNull();
    expect(result.current.notice).toEqual({ tone: "success", text: "The invitation to ann@acme.io was sent again." });
  });

  it("shows the server's message when a resend is refused (409)", async () => {
    onWrite = () => new ApiError("That invitation can no longer be resent. Send a new one.", 409);
    const { result } = await ready();
    await act(async () => void (await result.current.resend(TWO)));
    expect(result.current.notice).toEqual({ tone: "error", text: "That invitation can no longer be resent. Send a new one." });
    expect(result.current.busy).toBeNull();
  });

  it("revokes with a DELETE and reads the list again", async () => {
    const { result } = await ready();
    list = [TWO];
    await act(async () => void (await result.current.revoke(ONE)));
    expect(writes()).toEqual([["/org/invitations/inv_1", { method: "DELETE" }]]);
    expect(result.current.invitations).toEqual([TWO]);
    expect(result.current.notice).toEqual({ tone: "success", text: "The invitation to ann@acme.io was revoked." });
  });

  it("says so when the invitation to revoke is already gone, and the list drops it", async () => {
    onWrite = () => new ApiError("Invitation not found.", 404);
    const { result } = await ready();
    list = [TWO];
    await act(async () => void (await result.current.revoke(ONE)));
    expect(result.current.notice).toEqual({ tone: "error", text: "Invitation not found." });
    expect(result.current.invitations).toEqual([TWO]);
  });
});
