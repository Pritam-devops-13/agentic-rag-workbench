"use client";

import { useEffect, useRef } from "react";

import { LINK, REACH, makeParticles, particleCount, step, type Particle, type Pointer } from "@/lib/fluid";

const TONES = ["27, 122, 82", "20, 87, 60", "92, 168, 130"]; // greens of the sign-in palette, as r, g, b

/**
 * A quiet, living background: soft colour that drifts, and points joined by faint lines that part around the cursor.
 * It is decoration only (hidden from assistive technology, never takes a click) and stays still for anyone who has asked
 * their system for reduced motion. It also stops drawing while the tab is hidden.
 */
export function FluidBackground() {
  const canvas = useRef<HTMLCanvasElement>(null);

  useEffect(() => {
    const element = canvas.current;
    const query = window.matchMedia?.("(prefers-reduced-motion: reduce)");
    if (!element || !query) return; // no canvas or no way to ask: leave the soft colour, still
    let teardown: (() => void) | null = null;

    // Everything below exists only while motion is allowed: nothing is set up for someone who asked for reduced motion,
    // and it is built or torn down if that setting changes while the page is open.
    const begin = () => {
      const context = element.getContext("2d");
      if (!context) return;
      let width = 0;
      let height = 0;
      let points: Particle[] = [];
      let pointer: Pointer = null;
      let frame = 0;
      let last = 0;

      const resize = () => {
        width = window.innerWidth;
        height = window.innerHeight;
        const ratio = Math.min(window.devicePixelRatio || 1, 2);
        element.width = Math.round(width * ratio);
        element.height = Math.round(height * ratio);
        context.setTransform(ratio, 0, 0, ratio, 0, 0);
        points = makeParticles(particleCount(width, height), width, height);
      };

      const draw = () => {
        context.clearRect(0, 0, width, height);
        if (pointer) {
          const glow = context.createRadialGradient(pointer.x, pointer.y, 0, pointer.x, pointer.y, REACH * 1.8);
          glow.addColorStop(0, "rgba(27, 122, 82, 0.10)");
          glow.addColorStop(1, "rgba(27, 122, 82, 0)");
          context.fillStyle = glow;
          context.fillRect(0, 0, width, height);
        }
        for (let i = 0; i < points.length; i++) {
          for (let j = i + 1; j < points.length; j++) {
            const distance = Math.hypot(points[i].x - points[j].x, points[i].y - points[j].y);
            if (distance < LINK) {
              context.strokeStyle = `rgba(27, 122, 82, ${(1 - distance / LINK) * 0.16})`;
              context.lineWidth = 1;
              context.beginPath();
              context.moveTo(points[i].x, points[i].y);
              context.lineTo(points[j].x, points[j].y);
              context.stroke();
            }
          }
        }
        for (const p of points) {
          context.fillStyle = `rgba(${TONES[p.tone]}, ${p.a})`;
          context.beginPath();
          context.arc(p.x, p.y, p.r, 0, Math.PI * 2);
          context.fill();
        }
      };

      const tick = (time: number) => {
        const scale = last ? Math.min((time - last) / 16.67, 3) : 1;
        last = time;
        step(points, width, height, pointer, scale);
        draw();
        frame = requestAnimationFrame(tick);
      };
      const play = () => { if (!frame && !document.hidden) { last = 0; frame = requestAnimationFrame(tick); } };
      const pause = () => { cancelAnimationFrame(frame); frame = 0; };
      const onMove = (event: PointerEvent) => { pointer = { x: event.clientX, y: event.clientY }; };
      const onLeave = () => { pointer = null; };
      const onVisibility = () => (document.hidden ? pause() : play());

      resize();
      play();
      window.addEventListener("resize", resize);
      window.addEventListener("pointermove", onMove, { passive: true });
      document.documentElement.addEventListener("pointerleave", onLeave);
      document.addEventListener("visibilitychange", onVisibility);
      teardown = () => {
        pause();
        window.removeEventListener("resize", resize);
        window.removeEventListener("pointermove", onMove);
        document.documentElement.removeEventListener("pointerleave", onLeave);
        document.removeEventListener("visibilitychange", onVisibility);
        context.clearRect(0, 0, width, height);
        teardown = null;
      };
    };

    const onPreference = () => { if (query.matches) teardown?.(); else if (!teardown) begin(); };
    if (!query.matches) begin();
    query.addEventListener?.("change", onPreference);
    return () => {
      teardown?.();
      query.removeEventListener?.("change", onPreference);
    };
  }, []);

  return (
    <div className="fluid" aria-hidden="true">
      <span className="fluid__blob fluid__blob--a" />
      <span className="fluid__blob fluid__blob--b" />
      <span className="fluid__blob fluid__blob--c" />
      <canvas ref={canvas} />
    </div>
  );
}
