/** What to say while an answer has not started. Nothing for the first few seconds (most answers start by then); after
 *  that the seconds waited, so a model that takes a while to start does not look like a hang. It says only what is known:
 *  nothing has come back yet. It does not claim the model is "thinking", because the page cannot tell. */
export const WAIT_LABEL_AFTER_SECONDS = 4;

export function waitLabel(seconds: number): string | null {
  if (!Number.isFinite(seconds) || seconds < WAIT_LABEL_AFTER_SECONDS) return null;
  return `Waiting for the model… ${Math.floor(seconds)} s`;
}
