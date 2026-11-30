const DAY = /^(\d{4})-(\d{2})-(\d{2})$/;
const MS_PER_DAY = 86_400_000;

/** `YYYY-MM-DD` as the UTC millisecond that day began, or null when the text is not a real calendar day. */
function dayStart(day: string): number | null {
  const match = DAY.exec(day);
  if (match === null) return null;
  const [year, month, date] = [Number(match[1]), Number(match[2]), Number(match[3])];
  const start = Date.UTC(year, month - 1, date);
  const check = new Date(start);
  return check.getUTCFullYear() === year && check.getUTCMonth() === month - 1 && check.getUTCDate() === date ? start : null;
}

/** `YYYY-MM-DD` as a short date in the reader's language ("5 dic 2026"), read in UTC like every calendar day in the panel. */
export function dayText(day: string, locale: string): string | null {
  const start = dayStart(day);
  if (start === null) return null;
  return new Intl.DateTimeFormat(locale, { month: "short", day: "numeric", year: "numeric", timeZone: "UTC" }).format(
    new Date(start),
  );
}

/** The viewer's own calendar date, as `YYYY-MM-DD`. */
export function localToday(now: Date = new Date()): string {
  const pad = (value: number) => String(value).padStart(2, "0");
  return `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}`;
}

/** Whole calendar days from `today` to `day` (negative once it has passed); null when either is not a day. */
export function daysUntil(day: string, today: string): number | null {
  const target = dayStart(day);
  const from = dayStart(today);
  if (target === null || from === null) return null;
  return Math.round((target - from) / MS_PER_DAY);
}
