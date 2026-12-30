export type ClockZone = { id: string; label: string; timeZone?: string; locale?: string };

/** The zones the clock card offers. "Local" is the device's own zone. */
export const CLOCK_ZONES: ClockZone[] = [
  { id: "local", label: "My local time" },
  { id: "et", label: "Eastern (ET)", timeZone: "America/New_York", locale: "en-US" },
  { id: "ct", label: "Central (CT)", timeZone: "America/Chicago", locale: "en-US" },
  { id: "gmt", label: "GMT (London)", timeZone: "Europe/London", locale: "en-GB" },
  { id: "au", label: "Australia (Sydney)", timeZone: "Australia/Sydney", locale: "en-AU" }
];

const KEY = "overview.clockZone";

export const zoneById = (id: string | null | undefined): ClockZone => CLOCK_ZONES.find((zone) => zone.id === id) ?? CLOCK_ZONES[0];

export function readZone(): ClockZone {
  try { return zoneById(window.localStorage.getItem(KEY)); } catch { return CLOCK_ZONES[0]; }
}

export function saveZone(zone: ClockZone): void {
  try { window.localStorage.setItem(KEY, zone.id); } catch { /* the choice is only a convenience */ }
}

/** The pieces of the clock card in `zone`: "2:44" and "AM", "Wed" and "04 Nov", and the zone's short name ("IST", "EST", "AEDT"). */
export function clockParts(date: Date, zone: ClockZone = CLOCK_ZONES[0]): { time: string; period: string; weekday: string; day: string; zoneName: string } {
  const timeZone = zone.timeZone;
  const parts = new Intl.DateTimeFormat(undefined, { hour: "numeric", minute: "2-digit", timeZone }).formatToParts(date);
  const time = parts.filter((part) => part.type === "hour" || part.type === "minute" || part.type === "literal").map((part) => part.value).join("").trim();
  const period = parts.find((part) => part.type === "dayPeriod")?.value ?? "";
  const own = timeZone ?? new Intl.DateTimeFormat().resolvedOptions().timeZone;
  // Short names such as "IST" exist only in the zone's own region locale; the default locale would print "GMT+5:30".
  const nameLocale = zone.locale ?? (own === "Asia/Kolkata" || own === "Asia/Calcutta" ? "en-IN" : undefined);
  const zoneName = new Intl.DateTimeFormat(nameLocale, { timeZoneName: "short", timeZone }).formatToParts(date).find((part) => part.type === "timeZoneName")?.value ?? "";
  return {
    time,
    period,
    weekday: new Intl.DateTimeFormat(undefined, { weekday: "short", timeZone }).format(date),
    day: new Intl.DateTimeFormat("en-GB", { day: "2-digit", month: "short", timeZone }).format(date),
    zoneName
  };
}
