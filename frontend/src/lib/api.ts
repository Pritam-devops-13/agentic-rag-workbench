const API_PREFIX = "/backend";

export class ApiError extends Error {
  constructor(
    message: string,
    public readonly status: number,
    public readonly requestId?: string
  ) {
    super(message);
  }
}

let csrfToken: string | null = null;
let csrfRequest: Promise<string> | null = null;

async function getCsrfToken(): Promise<string> {
  if (csrfToken) return csrfToken;
  if (!csrfRequest) {
    csrfRequest = fetch(`${API_PREFIX}/auth/csrf`, {
      credentials: "same-origin",
      cache: "no-store"
    })
      .then(async (response) => {
        if (!response.ok) throw await toApiError(response);
        const payload = (await response.json()) as { csrf_token: string };
        csrfToken = payload.csrf_token;
        return payload.csrf_token;
      })
      .finally(() => {
        csrfRequest = null;
      });
  }
  return csrfRequest;
}

async function toApiError(response: Response): Promise<ApiError> {
  let message = `Request failed (${response.status})`;
  try {
    const payload = (await response.json()) as {
      detail?: string | Array<{ msg?: string }>;
      error_msg?: string;
    };
    if (typeof payload.detail === "string") message = payload.detail;
    else if (Array.isArray(payload.detail)) {
      message = payload.detail.map((item) => item.msg).filter(Boolean).join(" ") || message;
    }
    else if (typeof payload.error_msg === "string") message = payload.error_msg;
  } catch {
    // A bounded generic message is safer than exposing an upstream body.
  }
  return new ApiError(message, response.status, response.headers.get("x-request-id") ?? undefined);
}

export async function apiRequest<T>(path: string, init: RequestInit = {}): Promise<T> {
  const response = await authenticatedFetch(path, init);
  if (response.status === 204) return undefined as T;
  return (await response.json()) as T;
}

export async function authenticatedFetch(path: string, init: RequestInit = {}): Promise<Response> {
  const method = (init.method ?? "GET").toUpperCase();
  const headers = new Headers(init.headers);
  if (!["GET", "HEAD", "OPTIONS"].includes(method)) {
    headers.set("X-CSRF-Token", await getCsrfToken());
  }
  if (init.body && !(init.body instanceof FormData) && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }
  const response = await fetch(`${API_PREFIX}${path}`, {
    ...init,
    method,
    headers,
    credentials: "same-origin",
    cache: "no-store"
  });
  if (!response.ok) {
    if (response.status === 401) {
      csrfToken = null;
      if (typeof window !== "undefined") window.dispatchEvent(new Event("ai-lab:unauthorized"));
    }
    throw await toApiError(response);
  }
  return response;
}

export function resetCsrfToken() {
  csrfToken = null;
}
