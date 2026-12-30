import { cleanup, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";

import { ModelCostShare } from "@/features/platform/model-cost-share";

import { ShareDonut } from "./share-donut";

afterEach(cleanup);

const money = (model: string, cost_usd: number, total_tokens: number, unpriced_calls = 0) => ({ model, cost_usd, total_tokens, unpriced_calls, calls: 1, input_tokens: 0, output_tokens: 0, estimated_tokens: 0 });

describe("ShareDonut", () => {
  it("describes the ring in words and gives the same numbers as a list", () => {
    render(<ShareDonut title="Tokens by model" items={[{ label: "luna", value: 700 }, { label: "haiku", value: 300 }]} format={(v) => `${v} tok`} total="1,000" />);
    expect(screen.getByRole("img")).toHaveAccessibleName("Tokens by model: luna 70%, haiku 30%");
    const list = screen.getByRole("list", { name: "Tokens by model, as a list" });
    expect(within(list).getByText("luna")).toBeInTheDocument();
    expect(within(list).getByText("700 tok")).toBeInTheDocument();
    expect(within(list).getByText("70%")).toBeInTheDocument();
  });

  it("puts the total in the middle", () => {
    render(<ShareDonut title="Cost by model" items={[{ label: "luna", value: 1 }]} format={String} total="$1.00" />);
    expect(screen.getByText("$1.00")).toBeInTheDocument();
  });

  it("says there is nothing to share out, and draws no ring, when there is nothing", () => {
    render(<ShareDonut title="Cost by model" items={[{ label: "luna", value: 0 }]} format={String} total="$0" />);
    expect(screen.getByText("Nothing to share out yet.")).toBeInTheDocument();
    expect(screen.queryByRole("img")).toBeNull();
  });
});

describe("ModelCostShare", () => {
  it("shows the share of priced spend, and says what was left out", () => {
    render(<ModelCostShare models={[money("luna", 3.9, 7000, 2), money("haiku", 0.1, 3000)]} />);
    expect(screen.getByRole("heading", { name: "Cost by model" })).toBeInTheDocument();
    expect(screen.getByText("98%")).toBeInTheDocument();
    expect(screen.getByText(/2 calls had no price and are not in these shares/)).toBeInTheDocument();
  });

  it("falls back to tokens, and says so, when no model has a price", () => {
    render(<ModelCostShare models={[money("luna", 0, 7000), money("haiku", 0, 3000)]} />);
    expect(screen.getByRole("heading", { name: "Tokens by model" })).toBeInTheDocument();
    expect(screen.getByText(/No model here has a price yet/)).toBeInTheDocument();
    expect(screen.getByText("70%")).toBeInTheDocument();
  });

  it("draws nothing for an API that sends no models", () => {
    const { container } = render(<ModelCostShare models={undefined} />);
    expect(container).toBeEmptyDOMElement();
  });
});
