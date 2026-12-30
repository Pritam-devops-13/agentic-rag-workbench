"use client";

import { ErrorPanel } from "@/components/errors/error-panel";

/** A failure inside one workspace page: the navigation around it stays usable. */
export default function WorkspaceError({ error, reset }: { error: Error & { digest?: string }; reset: () => void }) {
  return <ErrorPanel error={error} reset={reset} scope="page" />;
}
