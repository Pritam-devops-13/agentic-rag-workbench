import { describe, expect, it } from "vitest";

import { createLimiter } from "./limiter";

const tick = () => new Promise((resolve) => setTimeout(resolve, 0));

describe("createLimiter", () => {
  it("never has more than the limit in flight, and runs the rest in order", async () => {
    const run = createLimiter(2);
    let inFlight = 0;
    let peak = 0;
    const order: number[] = [];
    const gates: Array<() => void> = [];
    const task = (n: number) => run(async () => {
      inFlight += 1;
      peak = Math.max(peak, inFlight);
      order.push(n);
      await new Promise<void>((release) => gates.push(release));
      inFlight -= 1;
      return n;
    });
    const all = [1, 2, 3, 4, 5].map(task);
    await tick();
    expect(order).toEqual([1, 2]);
    gates.shift()!();
    await tick();
    expect(order).toEqual([1, 2, 3]);
    while (gates.length) { gates.shift()!(); await tick(); }
    expect(await Promise.all(all)).toEqual([1, 2, 3, 4, 5]);
    expect(peak).toBe(2);
    expect(order).toEqual([1, 2, 3, 4, 5]);
  });

  it("keeps going after a task fails, and passes the failure to its caller", async () => {
    const run = createLimiter(1);
    const failing = run(async () => { throw new Error("nope"); });
    const after = run(async () => "fine");
    await expect(failing).rejects.toThrow("nope");
    await expect(after).resolves.toBe("fine");
  });
});
