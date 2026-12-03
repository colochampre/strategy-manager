/** A calendar day as `YYYY-MM-DD`, in UTC: the day boundary the whole panel uses. */
export function dayOf(instant: Date | string): string {
  return new Date(instant).toISOString().slice(0, 10);
}

/**
 * A day as the instant the API takes, with its zone: the last second of that day in UTC, so a plan "until Dec 14"
 * runs through the 14th, the day the table shows. Its start would end the plan the evening before in Argentina.
 */
export function instantOf(day: string): string {
  return `${day}T23:59:59Z`;
}

/** A day plus months, the day clamped to the target month's last (Jan 31 plus a month is Feb 28). */
export function addMonths(day: string, months: number): string {
  const [year = 0, month = 1, date = 1] = day.split("-").map(Number);
  const target = new Date(Date.UTC(year, month - 1 + months, 1));
  const last = new Date(Date.UTC(target.getUTCFullYear(), target.getUTCMonth() + 1, 0)).getUTCDate();
  target.setUTCDate(Math.min(date, last));
  return dayOf(target);
}
