import { act, cleanup, renderHook, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "@/lib/api";

import { useAuth } from "./use-auth";

const apiRequest = vi.fn();
vi.mock("@/lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api")>()),
  apiRequest: (...args: unknown[]) => apiRequest(...args)
}));

const replace = vi.fn();
const realLocation = window.location;

beforeEach(() => {
  apiRequest.mockReset();
  replace.mockReset();
  Object.defineProperty(window, "location", { value: { ...realLocation, replace }, writable: true });
});
afterEach(() => {
  cleanup();
  Object.defineProperty(window, "location", { value: realLocation, writable: true });
});

const ME = { workos_id: "u", tenant_id: "o", role: "admin" };

describe("useAuth sign out", () => {
  it("goes to the workspace home after signing out, whatever page the user was on", async () => {
    apiRequest.mockImplementation(async (path: string) => (path === "/auth/me" ? ME : { message: "Logged out" }));
    const { result } = renderHook(() => useAuth());
    await waitFor(() => expect(result.current.user).not.toBeNull());
    await act(async () => result.current.signOut());
    expect(apiRequest).toHaveBeenCalledWith("/auth/logout", { method: "POST" });
    expect(replace).toHaveBeenCalledWith("/app?signed_out=1");
  });

  it("also goes there when the session had already ended (401)", async () => {
    apiRequest.mockImplementation(async (path: string) => {
      if (path === "/auth/me") return ME;
      throw new ApiError("Please log in.", 401);
    });
    const { result } = renderHook(() => useAuth());
    await waitFor(() => expect(result.current.user).not.toBeNull());
    await act(async () => result.current.signOut());
    expect(replace).toHaveBeenCalledWith("/app?signed_out=1");
  });

  it("stays put and shows the error when sign-out fails for another reason", async () => {
    apiRequest.mockImplementation(async (path: string) => {
      if (path === "/auth/me") return ME;
      throw new ApiError("Authentication provider unavailable.", 503);
    });
    const { result } = renderHook(() => useAuth());
    await waitFor(() => expect(result.current.user).not.toBeNull());
    await act(async () => result.current.signOut());
    expect(replace).not.toHaveBeenCalled();
    expect(result.current.error).toBe("Authentication provider unavailable.");
  });
});

describe("useAuth sign in", () => {
  it("returns to the page it started from, and asks for an account choice only when told to", async () => {
    const assign = vi.fn();
    Object.defineProperty(window, "location", { value: { ...realLocation, origin: "http://localhost:3000", pathname: "/app/chat", assign }, writable: true });
    apiRequest.mockRejectedValue(new ApiError("Please log in.", 401));
    const { result } = renderHook(() => useAuth());
    await waitFor(() => expect(result.current.loading).toBe(false));
    result.current.signIn();
    expect(assign).toHaveBeenLastCalledWith("/backend/auth/login?return_to=http%3A%2F%2Flocalhost%3A3000%2Fapp%2Fchat");
    result.current.signIn({ switchAccount: true });
    expect(assign).toHaveBeenLastCalledWith("/backend/auth/login?return_to=http%3A%2F%2Flocalhost%3A3000%2Fapp%2Fchat&prompt=select_account");
  });
});
