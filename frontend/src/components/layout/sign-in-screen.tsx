"use client";

import { ArrowRight, Ban, CircleAlert, Info, LoaderCircle, RotateCcw, Workflow } from "lucide-react";
import { useEffect, useState } from "react";

import { FluidBackground } from "@/components/layout/fluid-background";
import { PRODUCT_NAME } from "@/lib/brand";
import { safeLinkUrl } from "@/lib/links";

export type SignInOptions = { switchAccount?: boolean };

export { safeLinkUrl };

type Problem = "failed" | "not_invited";
type LinkKey = "support" | "privacy" | "terms" | "status";

// Build-time settings (NEXT_PUBLIC_* are inlined by Next, so each is named in full).
const CONFIGURED_LINKS: Record<LinkKey, string | undefined> = {
  support: process.env.NEXT_PUBLIC_SUPPORT_URL,
  privacy: process.env.NEXT_PUBLIC_PRIVACY_URL,
  terms: process.env.NEXT_PUBLIC_TERMS_URL,
  status: process.env.NEXT_PUBLIC_STATUS_URL
};

/** A link to the configured address; with none configured it stays in place and does nothing when clicked. */
function PageLink({ href, className, children }: { href: string | null; className?: string; children: string }) {
  return href
    ? <a className={className} href={href}>{children}</a>
    : <a className={className} href="#" onClick={(event) => event.preventDefault()}>{children}</a>;
}

/** What the page was opened with: a sign-out, or a failed sign-in that the API sent the browser back with. */
function readArrival() {
  const params = new URLSearchParams(window.location.search);
  const code = params.get("auth_error");
  const ref = params.get("ref") ?? "";
  return {
    signedOut: params.get("signed_out") === "1",
    // Only the two known outcomes are shown; any other value is treated as a plain failure, never echoed back.
    problem: (code === null ? null : code === "not_invited" ? "not_invited" : "failed") as Problem | null,
    // The reference is shown to the user to quote to support, so it is limited to the shape of a request id.
    reference: /^[A-Za-z0-9._-]{1,64}$/.test(ref) ? ref : null
  };
}

/**
 * The signed-out page. Sign-out sends the browser to /app?signed_out=1 and a failed sign-in comes back as
 * /app?auth_error=failed|not_invited&ref=<id>, so this page can say what happened. The query is removed once read so a
 * refresh does not repeat it. No raw provider error text is ever shown.
 */
export function SignInScreen({ onSignIn, links = CONFIGURED_LINKS }: { onSignIn: (options?: SignInOptions) => void; links?: Partial<Record<LinkKey, string>> }) {
  const [arrival] = useState(readArrival);
  const [problem, setProblem] = useState<Problem | null>(arrival.problem);
  const [redirecting, setRedirecting] = useState(false);
  const href = (key: LinkKey) => safeLinkUrl(links[key]);
  const support = href("support");

  useEffect(() => {
    if (arrival.signedOut || arrival.problem) window.history.replaceState(null, "", window.location.pathname);
  }, [arrival]);

  // Coming back to this page with the browser's Back button must not leave the button stuck on "Redirecting…".
  useEffect(() => {
    const restored = (event: PageTransitionEvent) => { if (event.persisted) setRedirecting(false); };
    window.addEventListener("pageshow", restored);
    return () => window.removeEventListener("pageshow", restored);
  }, []);

  function start(options?: SignInOptions) {
    if (redirecting) return;
    setProblem(null);
    setRedirecting(true);
    onSignIn(options);
  }


  return (
    <div className="signin">
      <FluidBackground />
      <div className="signin__main">
        <header className="signin__top">
          <div className="signin__brand">
            <span className="signin__logo" aria-hidden="true"><Workflow size={20} /></span>
            <span>{PRODUCT_NAME}</span>
          </div>
          <PageLink className="signin__link" href={support}>Contact support</PageLink>
        </header>

        <main className="signin__content">
          <div className="signin__intro">
            <h1>Answers from your organization’s documents, <span>with the sources.</span></h1>
            <p>Ask questions about your files and get answers that point to the exact page and version they came from.</p>
          </div>

          <section className="signin__card" aria-labelledby="signin-title">
            {arrival.signedOut && !problem && <p className="signin__notice" role="status">You have been signed out.</p>}

            {problem === "failed" && (
              <div className="signin__alert" role="alert">
                <CircleAlert size={20} aria-hidden="true" />
                <div>
                  <strong>We couldn’t sign you in</strong>
                  <p>Your organization’s sign-in page returned an error. Try again, or contact {support ? "support" : "your administrator"} if it keeps happening.</p>
                  {arrival.reference && <small>Reference: {arrival.reference}</small>}
                </div>
              </div>
            )}

            {problem === "not_invited" && (
              <div className="signin__alert signin__alert--notice" role="alert">
                <Ban size={20} aria-hidden="true" />
                <div>
                  <strong>This account hasn’t been invited</strong>
                  <p>That account doesn’t have access to {PRODUCT_NAME} yet. Ask your administrator to invite you.</p>
                </div>
              </div>
            )}

            {!problem && (
              <div className="signin__heading">
                <h2 id="signin-title">Sign in to your workspace</h2>
                <p>Use your organization account to continue.</p>
              </div>
            )}
            {problem && <h2 id="signin-title" className="sr-only">Sign in to your workspace</h2>}

            {problem === "not_invited" ? (
              <button type="button" className="signin__cta signin__cta--outline" onClick={() => start({ switchAccount: true })}>Use a different account</button>
            ) : (
              <button type="button" className="signin__cta" disabled={redirecting} onClick={() => start()}>
                {redirecting ? <LoaderCircle className="spin" size={18} aria-hidden="true" /> : problem === "failed" ? <RotateCcw size={18} aria-hidden="true" /> : null}
                {redirecting ? "Redirecting…" : problem === "failed" ? "Try again" : "Continue with your organization"}
                {!redirecting && !problem && <ArrowRight size={18} aria-hidden="true" />}
              </button>
            )}

            {redirecting && <p className="signin__hint" role="status"><Info size={18} aria-hidden="true" />Taking you to your organization’s sign-in page…</p>}
            {!redirecting && !problem && <p className="signin__hint"><Info size={18} aria-hidden="true" />You’ll be taken to your organization’s sign-in page. Can’t get in? Ask your administrator to invite you.</p>}
            {problem && <div className="signin__support"><PageLink className="signin__link" href={support}>Contact support</PageLink></div>}
          </section>
        </main>

        <footer className="signin__foot">
          <span>© {new Date().getFullYear()} {PRODUCT_NAME}</span>
          <nav aria-label="Legal">
            <PageLink className="signin__link" href={href("privacy")}>Privacy</PageLink>
            <PageLink className="signin__link" href={href("terms")}>Terms</PageLink>
            <PageLink className="signin__link" href={href("status")}>Status</PageLink>
          </nav>
        </footer>
      </div>

    </div>
  );
}
