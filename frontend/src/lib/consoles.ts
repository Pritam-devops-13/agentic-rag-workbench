import { safeLinkUrl } from "@/lib/links";

export type ConsoleKey = "mlflow" | "seaweedfs" | "rabbitmq" | "grafana" | "alertmanager";

// Where each console listens in the supplied Docker setup, on the same machine as the UI.
const LOCAL: Record<ConsoleKey, { port: number; path?: string }> = {
  mlflow: { port: 5000 },
  seaweedfs: { port: 8888 },
  rabbitmq: { port: 15672, path: "/#/queues" },
  grafana: { port: 3001 },
  alertmanager: { port: 9093 }
};

// Build-time overrides (NEXT_PUBLIC_* values are inlined by Next, so each is named in full).
const CONFIGURED: Record<ConsoleKey, string | undefined> = {
  mlflow: process.env.NEXT_PUBLIC_MLFLOW_URL,
  seaweedfs: process.env.NEXT_PUBLIC_SEAWEEDFS_URL,
  rabbitmq: process.env.NEXT_PUBLIC_RABBITMQ_URL,
  grafana: process.env.NEXT_PUBLIC_GRAFANA_URL,
  alertmanager: process.env.NEXT_PUBLIC_ALERTMANAGER_URL
};

type Where = { protocol: string; hostname: string };

/** Whether an address for this console was set when the UI was built. Without one, ``consoleUrl`` guesses the usual port on
 *  the host the browser is on, which is right for the supplied Docker setup but not a thing to link to from everywhere. */
export function isConsoleConfigured(key: ConsoleKey, configured: Record<ConsoleKey, string | undefined> = CONFIGURED): boolean {
  const set = safeLinkUrl(configured[key]);
  return Boolean(set && /^https?:/i.test(set));
}

/**
 * The address of one console. A configured https:// or http:// address wins; otherwise it is the console's usual port
 * on whichever host the browser reached the UI on, so it works on a laptop, on a LAN name or on a server without a
 * rebuild. It is never a fixed "localhost" that would be wrong anywhere else.
 */
export function consoleUrl(key: ConsoleKey, where?: Where, configured: Record<ConsoleKey, string | undefined> = CONFIGURED): string {
  const set = safeLinkUrl(configured[key]);
  if (set && /^https?:/i.test(set)) return set;
  const here = where ?? (typeof window === "undefined" ? { protocol: "http:", hostname: "localhost" } : window.location);
  const host = here.hostname.includes(":") && !here.hostname.startsWith("[") ? `[${here.hostname}]` : here.hostname;
  const { port, path = "" } = LOCAL[key];
  return `${here.protocol}//${host}:${port}${path}`;
}
