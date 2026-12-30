"use client";

import { ErrorPanel } from "@/components/errors/error-panel";

/** A failure above the workspace pages, such as the sign-in check or the shell itself. */
export default function RootError({ error, reset }: { error: Error & { digest?: string }; reset: () => void }) {
  return <ErrorPanel error={error} reset={reset} scope="app" />;
}
