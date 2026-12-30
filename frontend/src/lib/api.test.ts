import { afterEach, describe, expect, it, vi } from "vitest";

import { apiRequest, authenticatedFetch, resetCsrfToken } from "./api";

afterEach(() => {
  resetCsrfToken();
  vi.unstubAllGlobals();
});

describe("frontend API client", () => {
  it("bootstraps a CSRF token before an unsafe browser request", async () => {
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(new Response(JSON.stringify({ csrf_token: "derived-token" }), { status: 200 }))
      .mockResolvedValueOnce(new Response(JSON.stringify({ answer: "ok" }), { status: 200 }));
    vi.stubGlobal("fetch", fetchMock);

    await authenticatedFetch("/chat", { method: "POST", body: JSON.stringify({ question: "hello" }) });

    expect(fetchMock).toHaveBeenNthCalledWith(1, "/backend/auth/csrf", expect.objectContaining({ cache: "no-store" }));
    const mutation = fetchMock.mock.calls[1][1] as RequestInit;
    expect(fetchMock.mock.calls[1][0]).toBe("/backend/chat");
    expect(new Headers(mutation.headers).get("X-CSRF-Token")).toBe("derived-token");
    expect(new Headers(mutation.headers).get("Content-Type")).toBe("application/json");
  });

  it("does not replace the browser-generated multipart content type", async () => {
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(new Response(JSON.stringify({ csrf_token: "derived-token" }), { status: 200 }))
      .mockResolvedValueOnce(new Response(null, { status: 201 }));
    vi.stubGlobal("fetch", fetchMock);
    const body = new FormData();
    body.set("file", new File(["content"], "notes.pdf", { type: "application/pdf" }));

    await authenticatedFetch("/rag/documents", { method: "POST", body });

    const mutation = fetchMock.mock.calls[1][1] as RequestInit;
    expect(new Headers(mutation.headers).has("Content-Type")).toBe(false);
  });

  it("surfaces bounded API details and the request reference", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response(
      JSON.stringify({ detail: "The service is temporarily unavailable." }),
      { status: 503, headers: { "X-Request-ID": "request-123" } }
    )));

    const request = apiRequest("/health");
    await expect(request).rejects.toMatchObject({
      message: "The service is temporarily unavailable.",
      status: 503,
      requestId: "request-123"
    });
  });

  it("shows APISIX rate-limit messages", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response(
      JSON.stringify({ error_msg: "Too many requests. Please slow down." }),
      { status: 429 }
    )));

    await expect(apiRequest("/health")).rejects.toMatchObject({
      message: "Too many requests. Please slow down.",
      status: 429
    });
  });
});
