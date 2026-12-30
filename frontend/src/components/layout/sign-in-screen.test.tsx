import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { PRODUCT_NAME } from "@/lib/brand";

import { SignInScreen, safeLinkUrl } from "./sign-in-screen";

afterEach(() => {
  cleanup();
  window.history.replaceState(null, "", "/");
});

const SUPPORT = "mailto:help@example.org";

describe("SignInScreen", () => {
  it("starts the sign-in from one clear button", () => {
    const onSignIn = vi.fn();
    render(<SignInScreen onSignIn={onSignIn} />);
    expect(screen.getByRole("heading", { level: 1, name: /Answers from your organization.s documents, with the sources\./ })).toBeInTheDocument();
    expect(screen.getByRole("heading", { level: 2, name: "Sign in to your workspace" })).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /Continue with your organization/ }));
    expect(onSignIn).toHaveBeenCalledTimes(1);
  });

  it("does not name the identity vendor or the local model in its copy", () => {
    render(<SignInScreen onSignIn={vi.fn()} />);
    expect(document.body.textContent).not.toMatch(/WorkOS|Ollama|local model/i);
  });

  it("confirms a sign-out once, and not on a plain visit", () => {
    render(<SignInScreen onSignIn={vi.fn()} />);
    expect(screen.queryByText("You have been signed out.")).toBeNull();
    cleanup();

    window.history.replaceState(null, "", "/app?signed_out=1");
    render(<SignInScreen onSignIn={vi.fn()} />);
    expect(screen.getByText("You have been signed out.")).toBeInTheDocument();
    expect(window.location.search).toBe(""); // a refresh does not repeat it
  });

  it("is one centred column: no side panel, no sample answer", () => {
    render(<SignInScreen onSignIn={vi.fn()} />);
    expect(document.querySelector("aside")).toBeNull();
    expect(screen.queryByText(/Example answer|Fee Structure/)).toBeNull();
    expect(screen.getByRole("heading", { level: 2, name: "Sign in to your workspace" })).toBeInTheDocument();
  });

  it("shows the product name from one place, not a hard-coded one", () => {
    render(<SignInScreen onSignIn={vi.fn()} />);
    expect(screen.getAllByText(new RegExp(PRODUCT_NAME)).length).toBeGreaterThanOrEqual(2); // header and footer
    expect(document.body.textContent).not.toContain("AI Engineer Lab");
  });

  it("has a decorative background that assistive technology and clicks ignore", () => {
    render(<SignInScreen onSignIn={vi.fn()} />);
    const background = document.querySelector(".fluid");
    expect(background).toHaveAttribute("aria-hidden", "true");
    expect(background?.querySelector("canvas")).not.toBeNull();
  });

  it("tells the user where to get access", () => {
    render(<SignInScreen onSignIn={vi.fn()} />);
    expect(screen.getByText(/Ask your administrator to invite you/)).toBeInTheDocument();
  });

  it("keeps Contact support, Privacy, Terms and Status in place, and clicking an unconfigured one does nothing", () => {
    render(<SignInScreen onSignIn={vi.fn()} links={{}} />);
    for (const name of ["Contact support", "Privacy", "Terms", "Status"]) {
      const link = screen.getByRole("link", { name });
      expect(link).toBeInTheDocument();
      expect(fireEvent.click(link)).toBe(false); // default prevented: no jump, no navigation, no error
    }
    expect(window.location.hash).toBe("");
  });

  it("uses a configured address, but never a script URL", () => {
    render(<SignInScreen onSignIn={vi.fn()} links={{ support: SUPPORT, privacy: "https://example.org/privacy", terms: "javascript:alert(1)" }} />);
    expect(screen.getByRole("link", { name: "Contact support" })).toHaveAttribute("href", SUPPORT);
    expect(screen.getByRole("link", { name: "Privacy" })).toHaveAttribute("href", "https://example.org/privacy");
    expect(screen.getByRole("link", { name: "Terms" })).toHaveAttribute("href", "#");
    expect(safeLinkUrl("  ")).toBeNull();
  });
});

describe("SignInScreen states", () => {
  it("A: shows a spinner, stops accepting clicks and announces the redirect", () => {
    const onSignIn = vi.fn();
    render(<SignInScreen onSignIn={onSignIn} />);
    fireEvent.click(screen.getByRole("button", { name: /Continue with your organization/ }));
    const button = screen.getByRole("button", { name: /Redirecting/ });
    expect(button).toBeDisabled();
    fireEvent.click(button);
    expect(onSignIn).toHaveBeenCalledTimes(1);
    expect(screen.getByRole("status")).toHaveTextContent("Taking you to your organization’s sign-in page…");
  });

  it("A: recovers when the page is restored from the back/forward cache", () => {
    render(<SignInScreen onSignIn={vi.fn()} />);
    fireEvent.click(screen.getByRole("button", { name: /Continue with your organization/ }));
    const event = new Event("pageshow") as PageTransitionEvent;
    Object.defineProperty(event, "persisted", { value: true });
    act(() => { window.dispatchEvent(event); });
    expect(screen.getByRole("button", { name: /Continue with your organization/ })).toBeEnabled();
  });

  it("B: shows the alert with the reference, offers Try again and keeps support one click away", () => {
    window.history.replaceState(null, "", "/app?auth_error=failed&ref=req_8f2-a");
    const onSignIn = vi.fn();
    render(<SignInScreen onSignIn={onSignIn} links={{ support: SUPPORT }} />);
    expect(screen.getByRole("alert")).toHaveTextContent("We couldn’t sign you in");
    expect(screen.getByRole("alert")).toHaveTextContent("Reference: req_8f2-a");
    expect(screen.getAllByRole("link", { name: "Contact support" })).toHaveLength(2); // the header, and again under the button
    expect(window.location.search).toBe("");
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(onSignIn).toHaveBeenCalledWith(undefined);
    expect(screen.queryByRole("alert")).toBeNull();
    expect(screen.getByRole("button", { name: /Redirecting/ })).toBeDisabled();
  });

  it("B: never echoes an unknown error code or an odd reference", () => {
    window.history.replaceState(null, "", "/app?auth_error=%3Cb%3Eboom&ref=%3Cscript%3E");
    render(<SignInScreen onSignIn={vi.fn()} links={{}} />);
    expect(screen.getByRole("alert")).toHaveTextContent("We couldn’t sign you in");
    expect(document.body.textContent).not.toMatch(/boom|script|Reference:/);
    expect(screen.getByRole("alert")).toHaveTextContent("contact your administrator");
  });

  it("C: says the account has no access and offers to switch account", () => {
    window.history.replaceState(null, "", "/app?auth_error=not_invited");
    const onSignIn = vi.fn();
    render(<SignInScreen onSignIn={onSignIn} links={{ support: SUPPORT }} />);
    expect(screen.getByRole("alert")).toHaveTextContent("This account hasn’t been invited");
    expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
    expect(screen.getAllByRole("link", { name: "Contact support" })).toHaveLength(2);
    fireEvent.click(screen.getByRole("button", { name: "Use a different account" }));
    expect(onSignIn).toHaveBeenCalledWith({ switchAccount: true });
  });
});
