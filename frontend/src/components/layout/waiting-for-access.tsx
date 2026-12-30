"use client";

import { AlertTriangle, Hourglass, LoaderCircle, RefreshCw } from "lucide-react";

import { Button } from "@/components/ui/button";

/** What a person sees, in place of every page except Chat, until an administrator puts them in a workspace. */
export function WaitingForAccess({ checking, onCheckAgain }: { checking: boolean; onCheckAgain: () => void }) {
  return (
    <section className="waiting-card" aria-labelledby="waiting-title">
      <span className="auth-card-icon"><Hourglass aria-hidden="true" /></span>
      <h1 id="waiting-title">Waiting for access</h1>
      <p>You are not in a workspace yet. An administrator will add you to one. Until then you can only use Chat.</p>
      <Button onClick={onCheckAgain} disabled={checking} icon={<RefreshCw size={17} />}>Check again</Button>
    </section>
  );
}

/** Shown while the answer is still on its way: a quiet note, so the full menu never flashes. */
export function CheckingAccess() {
  return <div className="waiting-card" role="status"><LoaderCircle className="spin" size={22} aria-hidden="true" /><p>Checking your workspace access…</p></div>;
}

/** The question could not be answered, which says nothing about whether the person is in a workspace. */
export function AccessCheckFailed({ onRetry }: { onRetry: () => void }) {
  return (
    <section className="waiting-card" role="alert">
      <span className="auth-card-icon auth-card-icon--error"><AlertTriangle aria-hidden="true" /></span>
      <h1>We couldn&apos;t check your access</h1>
      <p>Something went wrong while looking up your workspaces. Try again in a moment.</p>
      <Button onClick={onRetry} icon={<RefreshCw size={17} />}>Retry</Button>
    </section>
  );
}
