import { renderHook, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { useModelLabels } from "./use-model-labels";

const apiRequest = vi.fn();
vi.mock("@/lib/api", () => ({ apiRequest: (...args: unknown[]) => apiRequest(...args) }));

beforeEach(() => apiRequest.mockReset());

describe("useModelLabels", () => {
  it("shows the names first, then the provider's ids once they arrive", async () => {
    apiRequest.mockResolvedValue({ default: "luna", models: ["luna"], labels: { luna: "gpt-6-luna" } });
    const { result } = renderHook(() => useModelLabels());
    expect(result.current("luna")).toBe("luna");
    await waitFor(() => expect(result.current("luna")).toBe("gpt-6-luna"));
    expect(result.current("by-hand")).toBe("by-hand");
    expect(apiRequest).toHaveBeenCalledWith("/chat/models");
  });

  it("keeps the names when the labels cannot be read, and when the API has none", async () => {
    apiRequest.mockRejectedValue(new Error("403"));
    const failed = renderHook(() => useModelLabels());
    await waitFor(() => expect(apiRequest).toHaveBeenCalled());
    expect(failed.result.current("luna")).toBe("luna");
    apiRequest.mockResolvedValue({ default: "luna", models: ["luna"] });
    const bare = renderHook(() => useModelLabels());
    await waitFor(() => expect(apiRequest).toHaveBeenCalledTimes(2));
    expect(bare.result.current("luna")).toBe("luna");
  });
});
