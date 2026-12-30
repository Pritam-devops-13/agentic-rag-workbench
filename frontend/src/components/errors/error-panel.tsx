"use client";

import * as Sentry from "@sentry/nextjs";
import { AlertTriangle, RefreshCw } from "lucide-react";
import Link from "next/link";
import { useEffect } from "react";

import { Button } from "@/components/ui/button";
import { PRODUCT_NAME } from "@/lib/brand";

/**
 * What a person sees when a screen fails to render: a plain explanation, a way to retry, a way out, and a reference
 * to quote. The error's own text is only logged to the console, never shown: it can contain internal detail.
 */
export function ErrorPanel({ error, reset, scope }: { error: Error & { digest?: string }; reset: () => void; scope: "page" | "app" }) {
  useEffect(() => {
    console.error(error);
    Sentry.captureException(error);
  }, [error]);
  return (
    <div className={scope === "app" ? "auth-screen" : "page-stack"}>
      <div className={scope === "app" ? "auth-card" : "empty-state"} role="alert">
        {scope === "app" ? <span className="auth-card-icon auth-card-icon--error"><AlertTriangle /></span> : <span><AlertTriangle size={27} /></span>}
        {scope === "app" ? <h1>Something went wrong</h1> : <h2>This page hit a problem</h2>}
        <p>{scope === "app" ? `${PRODUCT_NAME} could not load. Try again, and contact your administrator if it keeps happening.` : "The rest of the workspace is still working. Try again, or go back to the overview."}{error.digest && <> Reference: <code>{error.digest}</code></>}</p>
        <div className="page-actions">
          <Button onClick={reset} icon={<RefreshCw size={16} />}>Try again</Button>
          {scope === "page" && <Link className="button button--secondary" href="/app">Go to the overview</Link>}
        </div>
      </div>
    </div>
  );
}
