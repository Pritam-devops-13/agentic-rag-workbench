import { describe, expect, it } from "vitest";

import { REACH, makeParticles, particleCount, step, type Particle } from "./fluid";

const point = (over: Partial<Particle> = {}): Particle => ({ x: 100, y: 100, vx: 0, vy: 0, bx: 0, by: 0, r: 1, a: 0.3, tone: 0, ...over });

describe("particleCount", () => {
  it("scales with the screen but stays within bounds", () => {
    expect(particleCount(360, 640)).toBe(24); // a phone is not crowded
    expect(particleCount(1440, 900)).toBe(81);
    expect(particleCount(7680, 4320)).toBe(110); // and a huge screen is not expensive
  });
});

describe("makeParticles", () => {
  it("places every point on screen with a gentle drift of its own", () => {
    const points = makeParticles(50, 800, 600);
    expect(points).toHaveLength(50);
    for (const p of points) {
      expect(p.x).toBeGreaterThanOrEqual(0); expect(p.x).toBeLessThanOrEqual(800);
      expect(p.y).toBeGreaterThanOrEqual(0); expect(p.y).toBeLessThanOrEqual(600);
      expect(Math.hypot(p.bx, p.by)).toBeLessThan(0.3);
      expect([0, 1, 2]).toContain(p.tone);
    }
  });
});

describe("step", () => {
  it("drifts on its own with no cursor", () => {
    const p = point({ vx: 0.2, vy: 0, bx: 0.2 });
    step([p], 800, 600, null);
    expect(p.x).toBeCloseTo(100.2);
  });

  it("pushes a point away from a cursor that is close, and not one that is far", () => {
    const near = point({ x: 110, y: 100 });
    const far = point({ x: 100 + REACH + 50, y: 100 });
    step([near, far], 800, 600, { x: 100, y: 100 });
    expect(near.vx).toBeGreaterThan(0.3); // away from a cursor on its left
    expect(far.vx).toBe(0);
  });

  it("settles back to its own drift after being pushed instead of flying off", () => {
    const p = point({ x: 400, y: 300, bx: 0.1, by: 0 });
    step([p], 800, 600, { x: 395, y: 300 });
    for (let i = 0; i < 400; i++) step([p], 800, 600, null);
    expect(p.vx).toBeCloseTo(0.1, 2);
  });

  it("never exceeds a top speed, however hard it is pushed", () => {
    const p = point({ x: 100.5, y: 100 });
    for (let i = 0; i < 20; i++) step([p], 800, 600, { x: 100, y: 100 });
    expect(Math.hypot(p.vx, p.vy)).toBeLessThanOrEqual(1.6001);
  });

  it("leaves one edge and comes back in at the other", () => {
    const right = point({ x: 830, vx: 1, bx: 1 });
    const top = point({ y: -30, vy: -1, by: -1 });
    step([right, top], 800, 600, null);
    expect(right.x).toBeLessThan(0);
    expect(top.y).toBeGreaterThan(600);
  });

  it("moves by the same amount of time on a faster screen", () => {
    const slow = point({ vx: 0.2, bx: 0.2 });
    const fast = point({ vx: 0.2, bx: 0.2 });
    step([slow], 800, 600, null, 1);
    step([fast], 800, 600, null, 0.5);
    step([fast], 800, 600, null, 0.5);
    expect(fast.x).toBeCloseTo(slow.x, 2);
  });
});
