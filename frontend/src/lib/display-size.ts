export type DisplaySize = "80" | "90" | "100";

export const DEFAULT_DISPLAY_SIZE: DisplaySize = "90";

export const DISPLAY_SIZES: { id: DisplaySize; label: string; hint: string }[] = [
  { id: "80", label: "Compact", hint: "More on screen" },
  { id: "90", label: "Standard", hint: "The default" },
  { id: "100", label: "Large", hint: "Bigger text and controls" }
];

const KEY = "display.size";

export const isDisplaySize = (value: unknown): value is DisplaySize => value === "80" || value === "90" || value === "100";

export function readDisplaySize(): DisplaySize {
  try {
    const stored = window.localStorage.getItem(KEY);
    return isDisplaySize(stored) ? stored : DEFAULT_DISPLAY_SIZE;
  } catch {
    return DEFAULT_DISPLAY_SIZE;
  }
}

/** Sets the size on the page (the styles read `data-display` on <html>) and remembers it; a browser that refuses storage still gets the size for this visit. */
export function applyDisplaySize(size: DisplaySize): void {
  document.documentElement.dataset.display = size;
  try { window.localStorage.setItem(KEY, size); } catch { /* only a convenience */ }
}
