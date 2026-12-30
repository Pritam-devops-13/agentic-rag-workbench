/** Test helpers: a streamed agent run as the server sends it (server-sent events). */

export type Frame = [event: string, data: object];

const encode = (frames: Frame[]): string => frames.map(([event, data]) => `event: ${event}\ndata: ${JSON.stringify(data)}\n\n`).join("");

/** A finished response with these frames, all there at once. */
export const sse = (...frames: Frame[]): Response => new Response(encode(frames), { status: 200, headers: { "Content-Type": "text/event-stream" } });

/** The closing frame of a run: the same body the blocking route returns. */
export const done = (extra: object = {}): Frame => ["done", { agent: "agent", final_answer: "Agent done", trace: [], model: "haiku", total_tokens: 3, task_type: "general", routing_model: null, routing_source: "rule", routing_tokens: 0, retry_count: 0, ...extra }];

/** A response that stays open: push frames when the test wants them, close or fail it when the test says so. */
export function open() {
  let controller!: ReadableStreamDefaultController<Uint8Array>;
  const encoder = new TextEncoder();
  const body = new ReadableStream<Uint8Array>({ start: (c) => { controller = c; } });
  return {
    response: new Response(body, { status: 200, headers: { "Content-Type": "text/event-stream" } }),
    push: (...frames: Frame[]) => controller.enqueue(encoder.encode(encode(frames))),
    close: () => controller.close(),
    fail: (error: unknown) => controller.error(error)
  };
}
