import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

const captureException = vi.hoisted(() => vi.fn());
vi.mock("@sentry/nextjs", () => ({ captureException }));

import { ErrorPanel } from "./error-panel";

vi.mock("next/link", () => ({ default: ({ href, children, ...rest }: { href: string; children: string }) => <a href={href} {...rest}>{children}</a> }));
afterEach(() => {
  cleanup();
  captureException.mockClear();
});

describe("ErrorPanel", () => {
  it("explains the failure without showing the error's own text, offers retry and a way out", () => {
    const spy = vi.spyOn(console, "error").mockImplementation(() => undefined);
    const reset = vi.fn();
    const failure = Object.assign(new Error("SELECT * FROM secrets failed"), { digest: "abc123" });
    render(<ErrorPanel error={failure} reset={reset} scope="page" />);
    expect(screen.getByRole("alert")).toHaveTextContent("This page hit a problem");
    expect(screen.getByRole("alert")).toHaveTextContent("Reference: abc123");
    expect(document.body.textContent).not.toContain("SELECT * FROM secrets");
    expect(screen.getByRole("link", { name: "Go to the overview" })).toHaveAttribute("href", "/app");
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(reset).toHaveBeenCalledTimes(1);
    expect(spy).toHaveBeenCalled();
    expect(captureException).toHaveBeenCalledWith(failure);
    spy.mockRestore();
  });

  it("has no link to the overview at the top level, where the overview may be what failed", () => {
    vi.spyOn(console, "error").mockImplementation(() => undefined);
    render(<ErrorPanel error={new Error("x")} reset={vi.fn()} scope="app" />);
    expect(screen.getByRole("heading", { name: "Something went wrong" })).toBeInTheDocument();
    expect(screen.queryByRole("link")).toBeNull();
  });
});
