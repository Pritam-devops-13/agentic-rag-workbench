/** Server-sent events: the frames in a buffer, and one frame as an event and its data. Pure, and the same for chat and for agents. */

export type SseEvent = { event: string; data: Record<string, unknown> };

/** The complete frames in ``buffer`` (they end at a blank line) and what is left over, which is the start of the next frame. */
export function splitFrames(buffer: string): { frames: string[]; rest: string } {
  const frames = buffer.split(/\r?\n\r?\n/);
  const rest = frames.pop() ?? "";
  return { frames, rest };
}

/** One frame as an event and its JSON data; null for a comment (a keep-alive ping), a frame with no data, or data that is not JSON. */
export function parseFrame(frame: string): SseEvent | null {
  const lines = frame.split(/\r?\n/);
  const event = lines.find((line) => line.startsWith("event:"))?.slice(6).trim() ?? "message";
  const raw = lines.filter((line) => line.startsWith("data:")).map((line) => line.slice(5).trim()).join("\n");
  if (!raw) return null;
  try {
    const data = JSON.parse(raw);
    return data && typeof data === "object" && !Array.isArray(data) ? { event, data: data as Record<string, unknown> } : null;
  } catch {
    return null;
  }
}

/** The events that end a streamed /chat answer: `done` (whole), `error` (failed, or broken off with `interrupted: true`) and `blocked`
 *  (refused by a guardrail). A response that finishes, or breaks, without one of them was cut off: the server never got to say how it
 *  ended (a replica stopped, a proxy closed the connection). */
const TERMINAL_EVENTS: ReadonlySet<string> = new Set(["done", "error", "blocked"]);
export const isTerminalEvent = (event: string): boolean => TERMINAL_EVENTS.has(event);

/** Reads a streamed response to its end and hands each event to ``onEvent`` as it arrives. A frame split across two reads is joined
 *  first; what is left at the end (a last frame with no blank line after it) is still delivered. */
export async function readEvents(body: ReadableStream<Uint8Array>, onEvent: (event: SseEvent) => void): Promise<void> {
  const reader = body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  while (true) {
    const { done, value } = await reader.read();
    buffer += decoder.decode(value, { stream: !done });
    const { frames, rest } = splitFrames(buffer);
    buffer = rest;
    for (const frame of frames) {
      const event = parseFrame(frame);
      if (event) onEvent(event);
    }
    if (done) break;
  }
  const last = parseFrame(buffer);
  if (last) onEvent(last);
}
