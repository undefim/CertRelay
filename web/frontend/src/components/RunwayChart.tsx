import { useLayoutEffect, useMemo, useRef, useState } from "react";
import { addDays, differenceInCalendarDays, format } from "date-fns";
import { useI18n } from "./LocaleProvider";
import { expiryTone } from "../lib/status";
import { cn } from "../lib/utils";
import { windows, type buildForecast, type WindowEnd } from "../lib/forecast";
import type { Domain, Rollout } from "../types/api";

const HORIZON = 90;
const AXIS = 34;
const TOP = 30;

type Placed = {
  id: string;
  domain: string;
  day: number;
  failed: boolean;
  tone: "danger" | "warning" | "success";
  x: number;
  level: number;
};

function useWidth<T extends HTMLElement>() {
  const ref = useRef<T>(null);
  const [width, setWidth] = useState(0);
  useLayoutEffect(() => {
    const node = ref.current;
    if (!node) return;
    setWidth(node.clientWidth);
    const observer = new ResizeObserver(([entry]) => setWidth(Math.round(entry.contentRect.width)));
    observer.observe(node);
    return () => observer.disconnect();
  }, []);
  return [ref, width] as const;
}

/** Stack dots upward wherever they would otherwise overlap, so every certificate stays visible. */
function place(items: Omit<Placed, "level">[], size: number) {
  const levels: number[][] = [];
  return items.map((item) => {
    let level = 0;
    while (levels[level]?.some((x) => Math.abs(x - item.x) < size + 2)) level++;
    (levels[level] ??= []).push(item.x);
    return { ...item, level };
  });
}

/**
 * Every enabled certificate drawn as one dot on the day it expires, across the next 90 days.
 * Zones match the dashboard filters; the dashed line is where automatic renewal kicks in.
 */
export function RunwayChart({
  certificates,
  forecast,
  rollouts,
  asOf,
  renewDays,
  selected,
  onSelect,
  onPick,
}: {
  certificates: Domain[];
  forecast: ReturnType<typeof buildForecast>;
  rollouts: Map<string, Rollout>;
  asOf: number;
  renewDays?: number;
  selected?: WindowEnd;
  onSelect: (end: WindowEnd) => void;
  onPick: (id: string) => void;
}) {
  const { t } = useI18n();
  const [frame, width] = useWidth<HTMLDivElement>();
  const [hover, setHover] = useState<string | null>(null);
  const [focusIndex, setFocusIndex] = useState(0);

  const { upcoming, overdue, beyond } = useMemo(() => {
    const upcoming: Omit<Placed, "x" | "level">[] = [];
    const overdue: Domain[] = [];
    let beyond = 0;
    for (const cert of certificates) {
      if (!cert.enabled || !cert.expiresAt) continue;
      const date = new Date(cert.expiresAt);
      const day = differenceInCalendarDays(date, asOf);
      if (date.getTime() <= asOf) overdue.push(cert);
      else if (day > HORIZON) beyond++;
      else {
        const tone = expiryTone(day) as Placed["tone"];
        upcoming.push({ id: cert.id, domain: cert.domain, day, tone, failed: cert.status === "error" });
      }
    }
    upcoming.sort((a, b) => a.day - b.day || a.domain.localeCompare(b.domain));
    return { upcoming, overdue, beyond };
  }, [certificates, asOf]);

  const gutter = overdue.length ? 52 : 0;
  const plot = Math.max(0, width - gutter);
  const compact = width > 0 && width < 560;
  let size = compact ? 9 : 12;
  const x = (day: number) => gutter + size / 2 + 1 + (day / HORIZON) * (plot - size - 2);
  let dots = place(upcoming.map((d) => ({ ...d, x: x(d.day) })), size);
  if (Math.max(0, ...dots.map((d) => d.level)) > 10) {
    size = 7;
    dots = place(upcoming.map((d) => ({ ...d, x: x(d.day) })), size);
  }
  const step = size + 2;
  const tallest = Math.max(0, ...dots.map((d) => d.level + 1), overdue.length);
  const height = TOP + Math.max(compact ? 56 : 72, tallest * step + 22) + AXIS;
  const base = height - AXIS;
  const y = (level: number) => base - 8 - size / 2 - level * step;

  const zones = windows.map((w, i) => ({
    ...w,
    tone: (["danger", "warning", "success"] as const)[i],
    from: i === 0 ? gutter : x(w.start - 0.5),
    to: i === windows.length - 1 ? width : x(w.end + 0.5),
    count: forecast.ranges[i].count,
  }));

  const ticks = compact ? [0, 30, 60, 90] : [0, 7, 30, 60, 90];
  const active = dots.find((d) => d.id === hover);
  const dateAt = (day: number) => format(addDays(asOf, day), "MM/dd");
  const describe = (dot: Pick<Placed, "domain" | "day">) =>
    t("runway.dot", { domain: dot.domain, date: dateAt(dot.day), days: dot.day });
  const focusable = Math.min(focusIndex, dots.length - 1);

  return (
    <figure className="runway" aria-label={t("runway.title")}>
      <div className="runway-frame" ref={frame} style={{ height }}>
        {width > 0 && (
          <>
            <svg className="runway-canvas" width={width} height={height} aria-hidden="true">
              {zones.map((z) => (
                <g key={z.end} className={cn("runway-zone", `tone-${z.tone}`)} data-dim={selected !== undefined && selected !== z.end}>
                  <rect x={z.from} y={TOP - 6} width={Math.max(0, z.to - z.from)} height={base - TOP + 6} className="zone-band" />
                  <rect x={z.from + 1} y={base - 3} width={Math.max(0, z.to - z.from - 2)} height={3} rx={1.5} className="zone-track" />
                </g>
              ))}
              {gutter > 0 && (
                <line x1={gutter - 6} x2={gutter - 6} y1={TOP - 6} y2={base} className="runway-divider" />
              )}
              {renewDays !== undefined && renewDays > 0 && renewDays <= HORIZON && (
                <g className="runway-renew">
                  <line x1={x(renewDays)} x2={x(renewDays)} y1={TOP - 14} y2={base} />
                </g>
              )}
              {ticks.map((d) => (
                <line key={d} className="runway-tick" x1={x(d)} x2={x(d)} y1={base + 2} y2={base + 6} />
              ))}
            </svg>

            {renewDays !== undefined && renewDays > 0 && renewDays <= HORIZON && (
              <span
                className="runway-renew-label"
                style={{ left: x(renewDays), top: TOP - 22 }}
                data-flip={x(renewDays) > width - 150}
              >
                {t("runway.renewLine", { days: renewDays })}
              </span>
            )}

            {overdue.length > 0 && (
              <div className="runway-overdue" style={{ width: gutter - 12 }}>
                {overdue.slice(0, Math.floor((base - TOP) / step)).map((cert, i) => (
                  <button
                    key={cert.id}
                    type="button"
                    className="runway-dot tone-danger is-overdue"
                    style={{ width: size, height: size, left: (gutter - 12) / 2, top: y(i), ["--i" as string]: i }}
                    aria-label={t("runway.overdueDot", { domain: cert.domain })}
                    onClick={() => onPick(cert.id)}
                  />
                ))}
              </div>
            )}

            <div
              className="runway-dots"
              role="group"
              aria-label={t("runway.title")}
              onKeyDown={(e) => {
                if (!dots.length || (e.key !== "ArrowRight" && e.key !== "ArrowLeft")) return;
                e.preventDefault();
                const next = Math.max(0, Math.min(dots.length - 1, focusable + (e.key === "ArrowRight" ? 1 : -1)));
                setFocusIndex(next);
                setHover(dots[next].id);
                (e.currentTarget.children[next] as HTMLElement | undefined)?.focus();
              }}
            >
              {dots.map((dot, i) => (
                <button
                  key={dot.id}
                  type="button"
                  tabIndex={i === focusable ? 0 : -1}
                  className={cn("runway-dot", `tone-${dot.tone}`, dot.failed && "is-failed")}
                  data-dim={(selected !== undefined && !forecast.ranges.find((r) => r.end === selected)?.includes(dot.id)) || undefined}
                  data-active={hover === dot.id || undefined}
                  style={{ width: size, height: size, left: dot.x, top: y(dot.level), ["--i" as string]: Math.min(i, 40) }}
                  aria-label={describe(dot) + (dot.failed ? t("ui.listSep") + t("runway.tipFailed") : "")}
                  onPointerEnter={() => setHover(dot.id)}
                  onPointerLeave={() => setHover((h) => (h === dot.id ? null : h))}
                  onFocus={() => {
                    setFocusIndex(i);
                    setHover(dot.id);
                  }}
                  onBlur={() => setHover(null)}
                  onClick={() => onPick(dot.id)}
                />
              ))}
            </div>

            {active && (() => {
              const plan = rollouts.get(active.id);
              const flip = active.x > width - 220;
              return (
                <div
                  className="runway-tip"
                  role="presentation"
                  style={{
                    left: active.x,
                    top: y(active.level) - size / 2 - 10,
                    transform: `translate(${flip ? "calc(-100% + 18px)" : "-18px"}, -100%)`,
                  }}
                >
                  <strong>{active.domain}</strong>
                  <span>
                    {t("runway.tipDate", { date: format(addDays(asOf, active.day), "yyyy-MM-dd"), days: active.day })}
                  </span>
                  {active.failed && <span className="text-destructive">{t("runway.tipFailed")}</span>}
                  {plan && plan.total > 0 && (
                    <span>{t("runway.tipDeploy", { done: plan.completed, total: plan.total })}</span>
                  )}
                </div>
              );
            })()}

            <div className="runway-axis" style={{ top: base + 9 }} aria-hidden="true">
              {overdue.length > 0 && (
                <span className="text-destructive" style={{ left: (gutter - 12) / 2 }} data-align="center">
                  {t("runway.overdue")}
                </span>
              )}
              {ticks.map((d) => (
                <span key={d} style={{ left: x(d) }} data-align={d === 0 ? "start" : d === 90 ? "end" : "center"}>
                  <b>{d === 0 ? t("runway.today") : t("runway.days", { n: d })}</b>
                  {dateAt(d)}
                </span>
              ))}
            </div>

            {!dots.length && !overdue.length && <p className="runway-empty">{t("runway.empty")}</p>}
          </>
        )}
      </div>

      <figcaption className="runway-legend">
        {zones.map((z) => (
          <button
            key={z.end}
            type="button"
            className={`tone-${z.tone}`}
            aria-pressed={selected === z.end}
            aria-controls="certificate-ledger"
            title={t("ui.filterRange", { start: dateAt(z.start), end: dateAt(z.end), count: z.count })}
            onClick={() => onSelect(z.end)}
          >
            <i aria-hidden="true" />
            {t("ui.window", { start: z.start, end: z.end })}
            <b>{z.count}</b>
          </button>
        ))}
        {beyond > 0 && <span className="runway-beyond">{t("runway.beyond", { count: beyond })}</span>}
      </figcaption>
    </figure>
  );
}
