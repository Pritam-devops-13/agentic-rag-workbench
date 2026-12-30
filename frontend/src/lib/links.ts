/** A configured or model-written address is only used when it is an http(s) or mailto link: never a script URL. */
export function safeLinkUrl(value: string | undefined | null): string | null {
  const url = value?.trim();
  return url && /^(https?:\/\/|mailto:)/i.test(url) ? url : null;
}
