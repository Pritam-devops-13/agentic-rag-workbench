import { describe, expect, it } from "vitest";

import { parseTracesSampleRate, REDACTED, scrubSentryEvent, scrubUrl } from "./sentry";

describe("sentry helpers", () => {
  it("redacts sensitive query parameters in URLs without dropping safe ones", () => {
    const cleaned = scrubUrl("http://localhost:8000/auth/callback?code=abc&state=xyz&page=2#top");
    expect(cleaned).not.toContain("abc");
    expect(cleaned).not.toContain("xyz");
    expect(cleaned).toContain("page=2");
    expect(cleaned.endsWith("#top")).toBe(true);
  });

  it("strips request bodies, cookies, secrets, and user PII from events", () => {
    const event = {
      request: {
        url: "http://localhost:3000/app?token=secret-token&view=chat",
        query_string: "access_token=tok&tab=1",
        data: { prompt: "sensitive prompt" },
        cookies: { app_session: "opaque" },
        headers: {
          Authorization: "Bearer jwt",
          Cookie: "app_session=opaque",
          "X-CSRF-Token": "csrf",
          Accept: "application/json"
        }
      },
      user: { id: "user_1", email: "alice@example.com", ip_address: "127.0.0.1" },
      extra: { nested: { password: "pw", safe: "ok" } },
      contexts: { auth: { client_secret: "shh", mode: "bff" } },
      tags: { api_key: "key", scope: "app" }
    };

    const cleaned = scrubSentryEvent(event);
    expect(cleaned.request).not.toHaveProperty("data");
    expect(cleaned.request).not.toHaveProperty("cookies");
    expect(cleaned.request.headers).toEqual({
      Authorization: REDACTED,
      Cookie: REDACTED,
      "X-CSRF-Token": REDACTED,
      Accept: "application/json"
    });
    expect(cleaned.request.url).not.toContain("secret-token");
    expect(cleaned.request.url).toContain("view=chat");
    expect(cleaned.request.query_string).toBe("access_token=%5BFiltered%5D&tab=1");
    expect(cleaned.user).toEqual({ id: "user_1" });
    expect(cleaned.extra).toEqual({ nested: { password: REDACTED, safe: "ok" } });
    expect(cleaned.contexts).toEqual({ auth: { client_secret: REDACTED, mode: "bff" } });
    expect(cleaned.tags).toEqual({ api_key: REDACTED, scope: "app" });
  });

  it("removes user object when no opaque id exists", () => {
    const cleaned = scrubSentryEvent({ user: { email: "alice@example.com" } });
    expect(cleaned).not.toHaveProperty("user");
  });

  it("parses traces sample rates safely", () => {
    expect(parseTracesSampleRate(undefined)).toBe(0);
    expect(parseTracesSampleRate("")).toBe(0);
    expect(parseTracesSampleRate("abc")).toBe(0);
    expect(parseTracesSampleRate("-0.1")).toBe(0);
    expect(parseTracesSampleRate("1.5")).toBe(0);
    expect(parseTracesSampleRate("0.2")).toBe(0.2);
  });
});
