/**
 * The motion of the sign-in page's background: points that drift on their own and are nudged away from the cursor.
 * Pure functions on plain data, so the behaviour can be tested without a canvas or a browser.
 */
export type Particle = { x: number; y: number; vx: number; vy: number; bx: number; by: number; r: number; a: number; tone: number };
export type Pointer = { x: number; y: number } | null;

export const REACH = 150; // how far from the cursor a point feels it
export const LINK = 120; // how close two points must be to be joined by a line
const MAX_SPEED = 1.6;

/** More points on a bigger screen, within bounds, so a phone and a 4K monitor both look the same and stay cheap. */
export function particleCount(width: number, height: number): number {
  return Math.max(24, Math.min(110, Math.round((width * height) / 16000)));
}

export function makeParticles(count: number, width: number, height: number, random: () => number = Math.random): Particle[] {
  return Array.from({ length: count }, () => {
    const bx = (random() - 0.5) * 0.32;
    const by = (random() - 0.5) * 0.32;
    return { x: random() * width, y: random() * height, vx: bx, vy: by, bx, by, r: 1 + random() * 1.8, a: 0.25 + random() * 0.35, tone: Math.floor(random() * 3) };
  });
}

/** Advance every point one frame (mutates). `scale` is 1 at 60 fps, so the motion looks the same on faster screens. */
export function step(points: Particle[], width: number, height: number, pointer: Pointer, scale = 1): void {
  for (const p of points) {
    if (pointer) {
      const dx = p.x - pointer.x;
      const dy = p.y - pointer.y;
      const distance = Math.hypot(dx, dy);
      if (distance > 0 && distance < REACH) {
        const push = (1 - distance / REACH) * 0.9 * scale;
        p.vx += (dx / distance) * push;
        p.vy += (dy / distance) * push;
      }
    }
    // Ease back toward the point's own gentle drift, so a pushed point settles instead of flying away.
    p.vx += (p.bx - p.vx) * 0.03 * scale;
    p.vy += (p.by - p.vy) * 0.03 * scale;
    const speed = Math.hypot(p.vx, p.vy);
    if (speed > MAX_SPEED) { p.vx = (p.vx / speed) * MAX_SPEED; p.vy = (p.vy / speed) * MAX_SPEED; }
    p.x += p.vx * scale;
    p.y += p.vy * scale;
    // Leaving one edge, re-enter at the other, a little outside the screen so nothing pops in.
    const margin = 12;
    if (p.x < -margin) p.x = width + margin; else if (p.x > width + margin) p.x = -margin;
    if (p.y < -margin) p.y = height + margin; else if (p.y > height + margin) p.y = -margin;
  }
}
