import { describe, expect, it } from "vitest";

import { isTerminalEvent, parseFrame, readEvents, splitFrames, type SseEvent } from "./sse";

const stream = (...chunks: string[]) => new ReadableStream<Uint8Array>({ start(controller) { const encoder = new TextEncoder(); chunks.forEach((chunk) => controller.enqueue(encoder.encode(chunk))); controller.close(); } });

describe("splitFrames", () => {
  it("returns the whole frames and keeps the unfinished one for the next read", () => {
    expect(splitFrames("event: a\ndata: {}\n\nevent: b\ndata: {")).toEqual({ frames: ["event: a\ndata: {}"], rest: "event: b\ndata: {" });
    expect(splitFrames("")).toEqual({ frames: [], rest: "" });
  });
  it("accepts Windows line ends", () => {
    expect(splitFrames("event: a\r\ndata: {}\r\n\r\n").frames).toEqual(["event: a\r\ndata: {}"]);
  });
});

describe("parseFrame", () => {
  it("reads the event name and the JSON data", () => {
    expect(parseFrame('event: tool_call\ndata: {"id":1,"tool":"calculator"}')).toEqual({ event: "tool_call", data: { id: 1, tool: "calculator" } });
  });
  it("calls an event with no name a message, and joins data lines", () => {
    expect(parseFrame('data: {"a":\ndata: 1}')).toEqual({ event: "message", data: { a: 1 } });
  });
  it("ignores a keep-alive comment, a frame with no data, and data that is not an object", () => {
    expect(parseFrame(": ping")).toBeNull();
    expect(parseFrame("event: done")).toBeNull();
    expect(parseFrame("event: x\ndata: not json")).toBeNull();
    expect(parseFrame("event: x\ndata: [1,2]")).toBeNull();
    expect(parseFrame("event: x\ndata: 5")).toBeNull();
  });
});

describe("readEvents", () => {
  const collect = async (body: ReadableStream<Uint8Array>) => { const seen: SseEvent[] = []; await readEvents(body, (event) => seen.push(event)); return seen; };

  it("delivers each event in order", async () => {
    expect(await collect(stream('event: a\ndata: {"n":1}\n\nevent: b\ndata: {"n":2}\n\n'))).toEqual([{ event: "a", data: { n: 1 } }, { event: "b", data: { n: 2 } }]);
  });
  it("joins a frame that arrives in pieces, even one cut in the middle of a character", async () => {
    const whole = new TextEncoder().encode('event: a\ndata: {"t":"é"}\n\n');
    const cut = whole.indexOf(0xc3) + 1; // between the two bytes of é
    const body = new ReadableStream<Uint8Array>({ start(controller) { controller.enqueue(whole.slice(0, cut)); controller.enqueue(whole.slice(cut)); controller.close(); } });
    expect(await collect(body)).toEqual([{ event: "a", data: { t: "é" } }]);
  });
  it("still delivers a last frame that has no blank line after it", async () => {
    expect(await collect(stream('event: done\ndata: {"ok":true}'))).toEqual([{ event: "done", data: { ok: true } }]);
  });
  it("skips pings and broken frames without stopping", async () => {
    expect(await collect(stream(': ping\n\nevent: a\ndata: nope\n\nevent: b\ndata: {}\n\n'))).toEqual([{ event: "b", data: {} }]);
  });
  it("passes a failed connection on to the caller", async () => {
    const body = new ReadableStream<Uint8Array>({ start(controller) { controller.error(new Error("reset")); } });
    await expect(collect(body)).rejects.toThrow("reset");
  });
});

describe("isTerminalEvent", () => {
  it("is true for the events that end a streamed answer and false for the rest", () => {
    for (const event of ["done", "error", "blocked"]) expect(isTerminalEvent(event)).toBe(true);
    for (const event of ["token", "status", "ttft", "tool_call", "message"]) expect(isTerminalEvent(event)).toBe(false);
  });
});
