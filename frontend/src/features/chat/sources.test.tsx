import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { SourceList, SourcesButton, SourcesPanel } from "./sources";

const SOURCES = [
  { title: "Delhi schools reopen", url: "https://www.careerindia.com/news/a" },
  { title: "Top stories", url: "https://www.euronews.com/top" },
  { title: "World news", url: "https://euronews.com/world" },
  { title: "Rail access", url: "https://thehindu.com/rail" },
  { title: "More", url: "https://example.org/more" }
];

afterEach(cleanup);

describe("SourcesButton", () => {
  it("says how many sources there are and from which sites, three at most", () => {
    render(<SourcesButton sources={SOURCES} open={false} onToggle={() => {}} controls="panel" />);
    const button = screen.getByRole("button", { name: /Sources/ });
    expect(button).toHaveTextContent("careerindia.com · euronews.com · thehindu.com +1");
    expect(within(button).getByLabelText("5 sources")).toHaveTextContent("5");
    expect(button).toHaveAttribute("aria-expanded", "false");
    expect(button).toHaveAttribute("aria-controls", "panel");
  });

  it("reads 'source' for one", () => {
    render(<SourcesButton sources={SOURCES.slice(0, 1)} open onToggle={() => {}} controls="panel" />);
    expect(screen.getByLabelText("1 source")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Sources/ })).toHaveAttribute("aria-expanded", "true");
  });

  it("asks to be opened or closed when clicked", () => {
    const onToggle = vi.fn();
    render(<SourcesButton sources={SOURCES} open={false} onToggle={onToggle} controls="panel" />);
    fireEvent.click(screen.getByRole("button", { name: /Sources/ }));
    expect(onToggle).toHaveBeenCalledOnce();
  });
});

describe("SourcesPanel", () => {
  it("lists each page as a link that opens in a new tab, with its site under the title", () => {
    render(<SourcesPanel id="panel" sources={SOURCES} onClose={() => {}} />);
    const panel = screen.getByRole("complementary", { name: "Sources" });
    const links = within(panel).getAllByRole("link");
    expect(links).toHaveLength(5);
    expect(links[0]).toHaveAttribute("href", "https://www.careerindia.com/news/a");
    expect(links[0]).toHaveAttribute("target", "_blank");
    expect(links[0]).toHaveAttribute("rel", "noreferrer noopener");
    expect(links[0]).toHaveTextContent("Delhi schools reopen");
    expect(links[0]).toHaveTextContent("careerindia.com");
  });

  it("closes from its button and on Escape", () => {
    const onClose = vi.fn();
    render(<SourcesPanel id="panel" sources={SOURCES} onClose={onClose} />);
    fireEvent.click(screen.getByRole("button", { name: "Close sources" }));
    fireEvent.keyDown(screen.getByRole("complementary", { name: "Sources" }), { key: "Escape" });
    expect(onClose).toHaveBeenCalledTimes(2);
  });
});

describe("SourceList", () => {
  it("lists the pages under an answer, for a screen with no panel", () => {
    render(<SourceList sources={SOURCES.slice(0, 2)} />);
    expect(screen.getByRole("link", { name: "Delhi schools reopen" })).toHaveAttribute("href", "https://www.careerindia.com/news/a");
    expect(screen.getByRole("link", { name: "Top stories" })).toHaveAttribute("target", "_blank");
  });

  it("draws nothing without sources", () => {
    const { container } = render(<SourceList sources={[]} />);
    expect(container).toBeEmptyDOMElement();
  });
});
