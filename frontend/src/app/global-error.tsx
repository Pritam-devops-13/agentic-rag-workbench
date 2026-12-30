"use client";

import { ErrorPanel } from "@/components/errors/error-panel";

import "./globals.css";

/** The last resort: the root layout itself failed, so this page must bring its own <html> and styles. */
export default function GlobalError({ error, reset }: { error: Error & { digest?: string }; reset: () => void }) {
  return <html lang="en"><body><ErrorPanel error={error} reset={reset} scope="app" /></body></html>;
}
