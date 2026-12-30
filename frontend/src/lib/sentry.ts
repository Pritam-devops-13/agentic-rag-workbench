export const REDACTED = "[Filtered]";

const SENSITIVE_KEY_PARTS = [
  "authorization",
  "cookie",
  "csrf",
  "api_key",
  "apikey",
  "x-api-key",
  "password",
  "passwd",
  "secret",
  "token",
  "sealed_session",
  "verifier",
  "dsn"
];

const SENSITIVE_QUERY_KEYS = new Set([
  "code",
  "state",
  "token",
  "access_token",
  "refresh_token",
  "id_token",
  "code_verifier",
  "api_key",
  "apikey",
  "key",
  "secret",
  "password",
  "signature",
  "sig"
]);

function isSensitiveKey(key: string): boolean {
  const lowered = key.toLowerCase();
  return SENSITIVE_KEY_PARTS.some((part) => lowered.includes(part));
}

function scrubValue(value: unknown): unknown {
  if (Array.isArray(value)) return value.map(scrubValue);
  if (value !== null && typeof value === "object") {
    return scrubRecord(value as Record<string, unknown>);
  }
  return value;
}

export function scrubRecord(record: Record<string, unknown>): Record<string, unknown> {
  const cleaned: Record<string, unknown> = {};
  for (const [key, value] of Object.entries(record)) {
    cleaned[key] = isSensitiveKey(key) ? REDACTED : scrubValue(value);
  }
  return cleaned;
}

function scrubQueryString(query: string): string {
  if (!query) return query;
  const params = new URLSearchParams(query);
  for (const key of Array.from(new Set(params.keys()))) {
    if (SENSITIVE_QUERY_KEYS.has(key.toLowerCase()) || isSensitiveKey(key)) {
      params.set(key, REDACTED);
    }
  }
  return params.toString();
}

export function scrubUrl(rawUrl: string): string {
  const queryStart = rawUrl.indexOf("?");
  if (queryStart === -1) return rawUrl;
  const hashStart = rawUrl.indexOf("#", queryStart);
  const before = rawUrl.slice(0, queryStart);
  const query = hashStart === -1 ? rawUrl.slice(queryStart + 1) : rawUrl.slice(queryStart + 1, hashStart);
  const hash = hashStart === -1 ? "" : rawUrl.slice(hashStart);
  const scrubbed = scrubQueryString(query);
  return scrubbed ? `${before}?${scrubbed}${hash}` : `${before}${hash}`;
}

/**
 * Shared Sentry `beforeSend` hook: strips request bodies, cookies, sensitive headers/query params,
 * and PII fields from user objects before events leave the browser or Next.js server.
 */
export function scrubSentryEvent<T extends Record<string, unknown>>(event: T): T {
  const request = event.request;
  if (request !== null && typeof request === "object") {
    const req = { ...(request as Record<string, unknown>) };
    delete req.data;
    delete req.cookies;
    if (req.headers !== null && typeof req.headers === "object") {
      req.headers = scrubRecord(req.headers as Record<string, unknown>);
    }
    if (typeof req.url === "string") {
      req.url = scrubUrl(req.url);
    }
    if (typeof req.query_string === "string") {
      req.query_string = scrubQueryString(req.query_string);
    } else if (req.query_string !== null && typeof req.query_string === "object") {
      const qs = { ...(req.query_string as Record<string, unknown>) };
      for (const key of Object.keys(qs)) {
        if (SENSITIVE_QUERY_KEYS.has(key.toLowerCase()) || isSensitiveKey(key)) {
          qs[key] = REDACTED;
        }
      }
      req.query_string = qs;
    }
    (event as Record<string, unknown>).request = req;
  }

  const user = event.user;
  if (user !== null && typeof user === "object") {
    const u = user as Record<string, unknown>;
    if (u.id !== undefined) {
      (event as Record<string, unknown>).user = { id: u.id };
    } else {
      delete (event as Record<string, unknown>).user;
    }
  }

  if (event.extra !== null && typeof event.extra === "object") {
    (event as Record<string, unknown>).extra = scrubRecord(event.extra as Record<string, unknown>);
  }
  if (event.contexts !== null && typeof event.contexts === "object") {
    (event as Record<string, unknown>).contexts = scrubRecord(event.contexts as Record<string, unknown>);
  }
  if (event.tags !== null && typeof event.tags === "object") {
    (event as Record<string, unknown>).tags = scrubRecord(event.tags as Record<string, unknown>);
  }

  return event;
}

export const PRIVACY_DATA_COLLECTION = {
  userInfo: false,
  cookies: false,
  httpHeaders: { request: false, response: false },
  httpBodies: [] as never[],
  urlQueryParams: false,
  graphQL: { document: false, variables: false },
  genAI: { inputs: false, outputs: false },
  mcp: { inputs: false, outputs: false },
  databaseQueryData: false,
  queues: false,
  stackFrameVariables: false
};

export function parseTracesSampleRate(raw: string | undefined): number {
  if (!raw) return 0;
  const value = Number(raw);
  if (!Number.isFinite(value) || value < 0 || value > 1) return 0;
  return value;
}
