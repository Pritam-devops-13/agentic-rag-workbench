import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import ObservabilityPage from "./observability-page";

vi.mock("@/lib/api", () => ({ apiRequest: vi.fn().mockResolvedValue({ status: "ok", mlflow_reachable: true, gateway_reachable: true }) }));
afterEach(cleanup);

describe("ObservabilityPage", () => {
  it("opens the RabbitMQ queue list in a new tab", () => {
    render(<ObservabilityPage />);
    const card = screen.getByRole("link", { name: /RabbitMQ/ });
    expect(card).toHaveAttribute("href", "http://localhost:15672/#/queues");
    expect(card).toHaveAttribute("target", "_blank");
    expect(card).toHaveAttribute("rel", expect.stringContaining("noreferrer"));
  });

  it("does not link to Prometheus", () => {
    render(<ObservabilityPage />);
    expect(screen.queryByRole("link", { name: /Prometheus/ })).toBeNull();
  });

  it("keeps every other console card", () => {
    render(<ObservabilityPage />);
    for (const name of ["MLflow", "SeaweedFS", "Grafana", "RabbitMQ"]) {
      expect(screen.getByRole("link", { name: new RegExp(name) })).toBeInTheDocument();
    }
  });

  it("shows Alertmanager as coming soon, not as a link", () => {
    render(<ObservabilityPage />);
    expect(screen.queryByRole("link", { name: /Alertmanager/ })).toBeNull();
    expect(screen.getByText("Coming soon")).toBeInTheDocument();
    expect(document.querySelector(".observability-card--soon")).toHaveAttribute("aria-disabled", "true");
  });
});

it("shows only measured service health", async () => {
  render(<ObservabilityPage />);
  await screen.findByText("Reachable");
  expect(screen.queryByText("Status not monitored")).toBeNull();
  expect(document.querySelectorAll(".operations-status")).toHaveLength(1);
  expect(screen.getAllByText(/Open console/)).toHaveLength(4);
});
