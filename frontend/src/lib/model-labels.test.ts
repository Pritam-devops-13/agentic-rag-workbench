import { describe, expect, it } from "vitest";

import { labeller, labelsFrom, usageLabel } from "./model-labels";

describe("labelsFrom", () => {
  it("maps each model's name to its provider's id, leaving out a model that has none", () => {
    expect(labelsFrom([{ name: "Luna_model", model_id: "gpt-6-luna" }, { name: "by-hand", model_id: null }, { name: "other" }])).toEqual({ Luna_model: "gpt-6-luna" });
  });
  it("copes with no list at all (an API that predates it)", () => {
    expect(labelsFrom(undefined)).toEqual({});
    expect(labelsFrom(null)).toEqual({});
  });
});

describe("labeller", () => {
  it("names a model by its provider's id, and by its own name when there is none", () => {
    const label = labeller({ Luna_model: "gpt-6-luna" });
    expect(label("Luna_model")).toBe("gpt-6-luna");
    expect(label("by-hand")).toBe("by-hand");
    expect(labeller(undefined)("Luna_model")).toBe("Luna_model");
  });
  it("does not mistake an inherited property for a label", () => {
    expect(labeller({})("constructor")).toBe("constructor");
  });
});

describe("usageLabel", () => {
  it("uses the id the server worked out for the row, and the name when it has none", () => {
    expect(usageLabel({ model: "luna", model_id: "gpt-6-luna" })).toBe("gpt-6-luna");
    expect(usageLabel({ model: "haiku", model_id: null })).toBe("haiku");
    expect(usageLabel({ model: "haiku" })).toBe("haiku");
  });
});
