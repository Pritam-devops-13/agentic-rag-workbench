import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";

import { DisplaySizeMenu } from "./display-size-menu";

beforeEach(() => { window.localStorage.removeItem("display.size"); delete document.documentElement.dataset.display; });
afterEach(cleanup);

describe("Display size menu", () => {
  it("starts on Standard and lists the three sizes", async () => {
    render(<DisplaySizeMenu />);
    fireEvent.click(screen.getByRole("button", { name: /Zoom/ }));
    const options = screen.getAllByRole("menuitemradio");
    expect(options.map((option) => option.textContent)).toEqual(["CompactMore on screen", "StandardThe default", "LargeBigger text and controls"]);
    expect(screen.getByRole("menuitemradio", { name: /Standard/ })).toHaveAttribute("aria-checked", "true");
  });

  it("marks each option with its size, which is what the stylesheet draws the sample from", () => {
    render(<DisplaySizeMenu />);
    fireEvent.click(screen.getByRole("button", { name: /Zoom/ }));

    expect(screen.getAllByRole("menuitemradio").map((option) => option.getAttribute("data-size"))).toEqual(["80", "90", "100"]);
  });

  it("applies the chosen size to the page, remembers it and closes the menu", () => {
    render(<DisplaySizeMenu />);
    fireEvent.click(screen.getByRole("button", { name: /Zoom/ }));
    fireEvent.click(screen.getByRole("menuitemradio", { name: /Compact/ }));
    expect(document.documentElement.dataset.display).toBe("80");
    expect(window.localStorage.getItem("display.size")).toBe("80");
    expect(screen.getByRole("button", { name: /Zoom, Compact/ })).toBeInTheDocument();
    expect(screen.queryByRole("menu")).toBeNull();
  });

  it("reads the remembered size when it loads", async () => {
    window.localStorage.setItem("display.size", "100");
    render(<DisplaySizeMenu />);
    await Promise.resolve();
    expect(document.documentElement.dataset.display).toBe("100");
  });

  it("closes with Escape", () => {
    render(<DisplaySizeMenu />);
    fireEvent.click(screen.getByRole("button", { name: /Zoom/ }));
    fireEvent.keyDown(screen.getByRole("menu"), { key: "Escape" });
    expect(screen.queryByRole("menu")).toBeNull();
  });
});
