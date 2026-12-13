import { differenceInCalendarDays } from "date-fns";
import type { OverviewResponse } from "../types/api";

export const windows = [
  { start: 0, end: 7 },
  { start: 8, end: 30 },
  { start: 31, end: 90 },
] as const;
export type WindowEnd = (typeof windows)[number]["end"];

export function buildForecast(certificates: OverviewResponse["certificates"], asOf: number) {
  const daily = Array.from({ length: 91 }, () => [] as string[]);
  const days = new Map<string, number>();
  for (const cert of certificates) {
    if (!cert.enabled || !cert.expiresAt) continue;
    const date = new Date(cert.expiresAt);
    const day = differenceInCalendarDays(date, asOf);
    if (!(date.getTime() > asOf && day >= 0 && day <= 90)) continue;
    daily[day].push(cert.domain);
    days.set(cert.id, day);
  }
  let total = 0;
  const totals = daily.map((domains) => (total += domains.length));
  const ranges = windows.map(({ start, end }) => ({
    start,
    end,
    count: totals[end] - (totals[start - 1] ?? 0),
    includes(id: string) {
      const day = days.get(id);
      return day !== undefined && day >= start && day <= end;
    },
  }));
  return { daily, totals, ranges };
}
