import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";

import type { MoneyTotals } from "@/lib/platform-usage";

import { hasModelShare, ModelCostShare } from "./model-cost-share";

const model = (name: string, cost: number, tokens = 100, over: Partial<MoneyTotals> = {}) => ({ model: name, calls: 1, input_tokens: tokens, output_tokens: 0, total_tokens: tokens, estimated_tokens: 0, cost_usd: cost, unpriced_calls: 0, ...over });

afterEach(cleanup);

describe("hasModelShare", () => {
  it("needs at least two models to compare", () => {
    expect(hasModelShare(undefined)).toBe(false);
    expect(hasModelShare([])).toBe(false);
    expect(hasModelShare([model("luna", 3)])).toBe(false);
    expect(hasModelShare([model("luna", 3), model("haiku", 1)])).toBe(true);
  });
  it("counts the priced models when there are any: a model with no price is no slice of the cost", () => {
    expect(hasModelShare([model("luna", 3), model("haiku", 0)])).toBe(false);
  });
  it("falls back to tokens when no model has a price", () => {
    expect(hasModelShare([model("luna", 0, 500), model("haiku", 0, 300)])).toBe(true);
    expect(hasModelShare([model("luna", 0, 500), model("haiku", 0, 0)])).toBe(false);
  });
});

describe("ModelCostShare", () => {
  it("draws nothing for one model: a ring of one slice says what the table says", () => {
    const { container } = render(<ModelCostShare models={[model("luna", 3)]} />);
    expect(container).toBeEmptyDOMElement();
  });
  it("draws the cost share in a card when there are models to compare", () => {
    render(<ModelCostShare models={[model("luna", 3), model("haiku", 1)]} />);
    expect(screen.getByRole("heading", { name: "Cost by model" }).closest(".usage-card")).not.toBeNull();
  });
  it("says it is a share of tokens when no model has a price", () => {
    render(<ModelCostShare models={[model("luna", 0, 500), model("haiku", 0, 300)]} />);
    expect(screen.getByRole("heading", { name: "Tokens by model" })).toBeInTheDocument();
    expect(screen.getByText(/No model here has a price yet/)).toBeInTheDocument();
  });
  it("draws nothing against an API that sends no models", () => {
    const { container } = render(<ModelCostShare models={undefined} />);
    expect(container).toBeEmptyDOMElement();
  });
});
