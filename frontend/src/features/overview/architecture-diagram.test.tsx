import { cleanup, fireEvent, render } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";

import { EDGES, FLOWS, NODES } from "@/lib/architecture-diagram";

import { ArchitectureDiagram } from "./architecture-diagram";

afterEach(cleanup);

const node = (container: HTMLElement, id: string) => container.querySelector(`[data-node="${id}"]`) as SVGGElement;
const edge = (container: HTMLElement, id: string) => container.querySelector(`[data-edge="${id}"]`) as SVGGElement;
// Plain DOM lookups: role queries over this many SVG elements are slow.
const button = (container: HTMLElement, name: string) => Array.from(container.querySelectorAll("button")).find((item) => item.textContent === name) as HTMLButtonElement;
const panel = (container: HTMLElement, label: string) => container.querySelector(`section[aria-label="${label}"]`) as HTMLElement | null;
const now = (container: HTMLElement) => container.querySelector('[role="status"]');

describe("ArchitectureDiagram", () => {
  it("draws every component as a button and every connection", () => {
    const { container } = render(<ArchitectureDiagram />);
    for (const item of NODES) expect(container.querySelector(`[role="button"][aria-label="${item.label}: ${item.sub}"]`), item.id).not.toBeNull();
    expect(container.querySelectorAll("[data-node]")).toHaveLength(NODES.length);
  });

  it("draws only the main path at first, and hides the secondary connections", () => {
    const { container } = render(<ArchitectureDiagram />);
    const primary = EDGES.filter((item) => item.emphasis === "primary");
    expect(container.querySelectorAll("[data-edge]")).toHaveLength(primary.length);
    for (const item of EDGES) expect(edge(container, item.id) !== null, item.id).toBe(item.emphasis === "primary");
    expect(edge(container, "prometheus-api")).toBeNull();
    expect(edge(container, "api-postgres")).not.toBeNull();
    expect(edge(container, "grafana-prometheus")).not.toBeNull();
  });

  it("shows a box's secondary connections while it is hovered, and hides them again", () => {
    const { container } = render(<ArchitectureDiagram />);
    fireEvent.mouseEnter(node(container, "prometheus"));
    for (const id of ["prometheus-api", "prometheus-apisix", "prometheus-rabbit", "prometheus-mlflow"]) expect(edge(container, id).dataset.state, id).toBe("active");
    fireEvent.mouseLeave(node(container, "prometheus"));
    expect(edge(container, "prometheus-api")).toBeNull();
  });

  it("draws every connection with Show all connections, and goes back when it is switched off", () => {
    const { container } = render(<ArchitectureDiagram />);
    const toggle = button(container, "Show all connections");
    expect(toggle.getAttribute("aria-pressed")).toBe("false");
    fireEvent.click(toggle);
    expect(toggle.getAttribute("aria-pressed")).toBe("true");
    expect(container.querySelectorAll("[data-edge]")).toHaveLength(EDGES.length);
    expect(container.querySelectorAll('[data-state="dim"]')).toHaveLength(0);
    fireEvent.click(toggle);
    expect(edge(container, "prometheus-api")).toBeNull();
  });

  it("shows the secondary scrapes in the Monitoring request", () => {
    const { container } = render(<ArchitectureDiagram />);
    fireEvent.click(button(container, "Monitoring"));
    const monitoring = FLOWS.find((flow) => flow.id === "monitoring")!;
    fireEvent.click(button(container, "Show all"));
    for (const step of monitoring.steps) expect(edge(container, step.edge), step.edge).not.toBeNull();
  });

  it("lets each branch of the shared trunk be highlighted on its own", () => {
    const { container } = render(<ArchitectureDiagram />);
    fireEvent.mouseEnter(node(container, "redis"));
    expect(edge(container, "api-redis").dataset.state).toBe("active");
    expect(edge(container, "api-postgres").dataset.state).toBe("dim");
    expect(edge(container, "api-seaweed").dataset.state).toBe("dim");
    fireEvent.mouseLeave(node(container, "redis"));
    fireEvent.mouseEnter(node(container, "seaweed"));
    expect(edge(container, "api-seaweed").dataset.state).toBe("active");
    expect(edge(container, "api-redis").dataset.state).toBe("dim");
  });

  it("starts with nothing dimmed and the connections hidden from assistive technology", () => {
    const { container } = render(<ArchitectureDiagram />);
    expect(container.querySelectorAll('[data-state="dim"]')).toHaveLength(0);
    expect(edge(container, "apisix-api").getAttribute("aria-hidden")).toBe("true");
  });

  it("highlights a hovered component and what it touches, and dims the rest", () => {
    const { container } = render(<ArchitectureDiagram />);
    fireEvent.mouseEnter(node(container, "apisix"));
    expect(node(container, "apisix").dataset.state).toBe("active");
    expect(node(container, "ui").dataset.state).toBe("active");
    expect(node(container, "api").dataset.state).toBe("active");
    expect(edge(container, "apisix-api").dataset.state).toBe("active");
    expect(node(container, "redis").dataset.state).toBe("dim");
    expect(edge(container, "api-redis").dataset.state).toBe("dim");
    fireEvent.mouseLeave(node(container, "apisix"));
    expect(container.querySelectorAll('[data-state="dim"]')).toHaveLength(0);
  });

  it("highlights on keyboard focus too", () => {
    const { container } = render(<ArchitectureDiagram />);
    fireEvent.focus(node(container, "postgres"));
    expect(node(container, "postgres").dataset.state).toBe("active");
    expect(node(container, "browser").dataset.state).toBe("dim");
    fireEvent.blur(node(container, "postgres"));
    expect(node(container, "browser").dataset.state).toBe("idle");
  });

  it("pins a component on click or Enter and shows what it is and what it connects to", () => {
    const { container } = render(<ArchitectureDiagram />);
    expect(container.querySelector(".arch__hint")).not.toBeNull();
    fireEvent.click(node(container, "rabbit"));
    const about = panel(container, "About RabbitMQ")!;
    expect(about.textContent).toContain("only wakes workers up");
    expect(about.textContent).toContain("Job relay");
    expect(about.textContent).toContain("Workers");
    expect(node(container, "rabbit").getAttribute("aria-pressed")).toBe("true");
    fireEvent.mouseLeave(node(container, "rabbit"));
    expect(node(container, "workers").dataset.state).toBe("active"); // still pinned
    fireEvent.keyDown(node(container, "api"), { key: "Enter" });
    expect(panel(container, "About FastAPI API")).not.toBeNull();
  });

  it("lists the API's link to MLflow and the Ollama probe in the info panels, and shows them on hover", () => {
    const { container } = render(<ArchitectureDiagram />);
    fireEvent.mouseEnter(node(container, "api"));
    expect(edge(container, "api-mlflow").dataset.state).toBe("active");
    fireEvent.mouseLeave(node(container, "api"));
    expect(edge(container, "api-mlflow")).toBeNull();
    fireEvent.click(node(container, "api"));
    expect(panel(container, "About FastAPI API")!.textContent).toContain("traces, registry");
    fireEvent.click(node(container, "providers"));
    expect(panel(container, "About Model providers")!.textContent).toContain("probe (Ollama)");
    fireEvent.mouseEnter(node(container, "providers"));
    expect(edge(container, "prometheus-providers").dataset.state).toBe("active");
  });

  it("unpins on a second click and on Escape", () => {
    const { container } = render(<ArchitectureDiagram />);
    fireEvent.click(node(container, "mlflow"));
    fireEvent.click(node(container, "mlflow"));
    expect(container.querySelector('section[aria-label^="About"]')).toBeNull();
    fireEvent.click(node(container, "mlflow"));
    fireEvent.keyDown(container.querySelector(".arch")!, { key: "Escape" });
    expect(container.querySelector('section[aria-label^="About"]')).toBeNull();
    expect(node(container, "redis").dataset.state).toBe("idle");
  });

  it("follows a request step by step, numbering the connections and showing a caption", () => {
    const { container } = render(<ArchitectureDiagram />);
    const chat = FLOWS.find((flow) => flow.id === "chat")!;
    fireEvent.click(button(container, "A chat message"));
    expect(button(container, "A chat message").getAttribute("aria-pressed")).toBe("true");
    expect(now(container)!.textContent).toBe(`Step 1 of ${chat.steps.length}: ${chat.steps[0].caption}`);
    expect(edge(container, "browser-ui").dataset.state).toBe("active");
    expect(edge(container, "browser-ui").textContent).toContain("HTTPS");
    expect(edge(container, "browser-ui").querySelector(".arch__step")!.textContent).toBe("1");
    expect(edge(container, "ui-apisix").dataset.state).toBe("dim");
    expect(node(container, "redis").dataset.state).toBe("dim");
    fireEvent.click(button(container, "Next"));
    expect(edge(container, "ui-apisix").dataset.state).toBe("active");
    expect(now(container)!.textContent).toContain("Step 2 of");
    fireEvent.click(button(container, "Previous"));
    expect(edge(container, "ui-apisix").dataset.state).toBe("dim");
    fireEvent.click(button(container, "Show all"));
    for (const step of chat.steps) expect(edge(container, step.edge).dataset.state).toBe("active");
    expect(button(container, "Next").disabled).toBe(true);
  });

  it("has a path for each request the page offers, and All clears it", () => {
    const { container } = render(<ArchitectureDiagram />);
    for (const flow of FLOWS) {
      fireEvent.click(button(container, flow.label));
      expect(edge(container, flow.steps[0].edge).dataset.state).toBe("active");
    }
    fireEvent.click(button(container, "All"));
    expect(container.querySelectorAll('[data-state="dim"]')).toHaveLength(0);
    expect(now(container)).toBeNull();
  });

  it("clears a followed request on Escape, and choosing a request unpins the component", () => {
    const { container } = render(<ArchitectureDiagram />);
    fireEvent.click(node(container, "api"));
    fireEvent.click(button(container, "Monitoring"));
    expect(panel(container, "About FastAPI API")).toBeNull();
    expect(panel(container, "Steps: Monitoring")).not.toBeNull();
    fireEvent.keyDown(container.querySelector(".arch")!, { key: "Escape" });
    expect(container.querySelector('section[aria-label^="Steps"]')).toBeNull();
  });

  it("shows a monitoring connection's label only when it is highlighted", () => {
    const { container } = render(<ArchitectureDiagram />);
    fireEvent.click(button(container, "Show all connections"));
    expect(edge(container, "prometheus-api").textContent).toBe("");
    fireEvent.mouseEnter(node(container, "prometheus"));
    expect(edge(container, "prometheus-api").textContent).toContain("scrape");
  });

  it("has a legend for the groups and the two kinds of line", () => {
    const { container } = render(<ArchitectureDiagram />);
    const legend = Array.from(container.querySelectorAll(".arch__legend li")).map((item) => item.textContent);
    expect(legend).toEqual(["Edge", "Application", "AI", "Data", "Async jobs", "Identity", "Observability", "Request", "Monitoring"]);
  });
});
