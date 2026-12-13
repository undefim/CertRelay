import { useQuery } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { addDays, format } from "date-fns";
import { ChevronDown, Globe, RefreshCw, Server, ShieldCheck, Shield, X } from "lucide-react";
import { buildForecast, type WindowEnd } from "../lib/forecast";
import { RunwayChart } from "../components/RunwayChart";
import { Button } from "../components/ui/button";
import { Skeleton } from "../components/ui/skeleton";
import { Card, CardAction, CardContent, CardHeader, CardTitle } from "../components/ui/card";
import { EmptyState, Page, RefreshWarning } from "../components/Page";

import { StatusBadge } from "../components/StatusBadge";
import { useI18n } from "../components/LocaleProvider";
import { api } from "../lib/api";
import { createEventStream } from "../lib/sse";
import { expiryTone, type Tone } from "../lib/status";
import { cn } from "../lib/utils";
import type { OverviewResponse, SystemEvent } from "../types/api";

const toneText: Record<Tone, string> = {
  success: "text-success",
  warning: "text-warning",
  danger: "text-destructive",
  info: "text-primary",
  neutral: "text-foreground",
};

const eventDot: Record<SystemEvent["level"], string> = {
  info: "bg-muted-foreground/50",
  success: "bg-success",
  warning: "bg-warning",
  error: "bg-destructive",
};

export function Dashboard() {
  const { t, formatRelative, statusLabel, eventTypeLabel } = useI18n();
  const [filter, setFilter] = useState<"all" | "attention" | WindowEnd>("all");
  const attention = filter === "attention";
  const [expanded, setExpanded] = useState<Record<string, boolean>>({});
  const [picked, setPicked] = useState<{ id: string; at: number } | null>(null);
  const ledgerRef = useRef<HTMLDivElement>(null);

  // A certificate picked on the chart opens its row and scrolls it into view.
  useEffect(() => {
    if (!picked) return;
    const row = ledgerRef.current?.querySelector<HTMLElement>(`[data-cert="${picked.id}"]`);
    row?.scrollIntoView({ block: "center", behavior: "smooth" });
    row?.querySelector<HTMLElement>("button")?.focus({ preventScroll: true });
  }, [picked]);
  const {
    dataUpdatedAt,
    data: overview,
    isLoading,
    error,
    refetch,
    isFetching,
  } = useQuery<OverviewResponse>({
    queryKey: ["overview"],
    queryFn: () => api.get("/admin/overview"),
    refetchInterval: 30000,
  });

  const [liveEvents, setLiveEvents] = useState<SystemEvent[]>([]);

  useEffect(() => {
    const es = createEventStream();
    es.onMessage((event) => {
      if (event.payload?.heartbeat) return;
      setLiveEvents((prev) => [event, ...prev].slice(0, 50));
    });
    return () => es.close();
  }, []);

  const refreshButton = (
    <div className="flex items-center gap-3">
      {dataUpdatedAt > 0 && (
        <span className="text-xs text-muted-foreground tabular" aria-live="polite">
          {t("ui.asOf", { time: format(dataUpdatedAt, "HH:mm:ss") })}
        </span>
      )}
      <Button variant="outline" size="sm" onClick={() => void refetch()} disabled={isFetching}>
        <RefreshCw className={cn(isFetching && "animate-spin")} />
        {t("common.refresh")}
      </Button>
    </div>
  );

  if (isLoading) {
    return (
      <Page title={t("dashboard.title")} description={t("dashboard.description")}>
        <div className="space-y-5" role="status" aria-label={t("dashboard.loading")}>
          <Skeleton className="h-[22rem] rounded-xl" />
          <Skeleton className="h-64 rounded-xl" />
        </div>
      </Page>
    );
  }

  if (!overview) {
    return (
      <Page title={t("dashboard.title")} description={t("dashboard.description")}>
        <Card>
          <EmptyState
            title={t("dashboard.loadFailed")}
            hint={error instanceof Error ? error.message : undefined}
            action={
              <Button variant="outline" onClick={() => void refetch()}>
                {t("common.retry")}
              </Button>
            }
          />
        </Card>
      </Page>
    );
  }

  const { stats, certificates, nodes, automation } = overview;
  const liveIds = new Set(liveEvents.map((event) => event.id));
  const visibleEvents = [
    ...new Map([...liveEvents, ...overview.recentEvents].map((event) => [event.id, event])).values(),
  ]
    .sort((a, b) => b.createdAt.localeCompare(a.createdAt))
    .slice(0, 50);
  const enabled = certificates.filter((cert) => cert.enabled);
  const healthy = enabled.filter((cert) => cert.status === "active" && (cert.daysRemaining ?? 0) > 7).length;
  const rolloutRows = overview.rollouts ?? [];
  const nodeById = new Map(nodes.map((node) => [node.id, node]));
  const urgentCertificates = [...enabled].sort(
    (a, b) =>
      Number(b.status === "error") - Number(a.status === "error") || (a.daysRemaining ?? 0) - (b.daysRemaining ?? 0),
  );

  const formatInterval = (seconds: number) => {
    if (seconds >= 3600 && seconds % 3600 === 0) return t("duration.hours", { n: seconds / 3600 });
    if (seconds >= 60 && seconds % 60 === 0) return t("duration.minutes", { n: seconds / 60 });
    return t("duration.seconds", { n: seconds });
  };

  const plans = new Map(rolloutRows.map((row) => [row.domainId, row]));
  const entries = urgentCertificates
    .map((cert) => {
      const plan = plans.get(cert.id);
      const blocked = Boolean(plan?.failed.length || plan?.paused || plan?.held.length);
      const urgent = blocked || cert.status !== "active" || (cert.daysRemaining ?? 0) <= 7;
      return { cert, plan, urgent, blocked };
    })
    .sort((a, b) => Number(b.urgent) - Number(a.urgent));
  const issues = entries.filter((item) => item.urgent);
  const forecast = buildForecast(enabled, dataUpdatedAt);
  const range = forecast.ranges.find((r) => r.end === filter);
  const visible = range
    ? entries
        .filter(({ cert }) => range.includes(cert.id))
        .sort((a, b) => Date.parse(a.cert.expiresAt!) - Date.parse(b.cert.expiresAt!))
    : attention
      ? issues
      : entries;
  const expired = enabled.filter((cert) => cert.expiresAt && Date.parse(cert.expiresAt) <= dataUpdatedAt).length;
  const failedCerts = enabled.filter((cert) => cert.status === "error").length;
  const dueSoon = enabled.filter(
    (cert) => cert.status !== "error" && cert.daysRemaining !== null && cert.daysRemaining >= 0 && cert.daysRemaining <= 7 && !(cert.expiresAt && Date.parse(cert.expiresAt) <= dataUpdatedAt),
  ).length;
  const stuck = entries.filter((item) => item.blocked).length;
  const offline = stats.totalNodes - stats.onlineNodes;
  const problems = [
    { count: failedCerts, key: "pulse.failed", tone: "danger" },
    { count: expired, key: "pulse.expired", tone: "danger" },
    { count: dueSoon, key: "pulse.urgent", tone: "danger" },
    { count: stuck, key: "pulse.blocked", tone: "warning" },
    { count: offline, key: "pulse.offline", tone: "warning" },
    { count: stats.failedJobs, key: "pulse.jobs", tone: "warning" },
  ] as const;
  const open = problems.filter((p) => p.count > 0);
  const openCount = open.reduce((sum, p) => sum + p.count, 0);
  const pulseTone = open.some((p) => p.tone === "danger") ? "danger" : open.length ? "warning" : "success";
  const next = [...enabled]
    .filter((cert) => cert.daysRemaining !== null && cert.daysRemaining >= 0)
    .sort((a, b) => (a.daysRemaining ?? 0) - (b.daysRemaining ?? 0))[0];
  const stats4 = [
    { label: t("pulse.domains"), value: stats.totalDomains, to: "/domains" },
    { label: t("pulse.nodes"), value: stats.onlineNodes, suffix: stats.totalNodes, to: "/nodes", warn: offline > 0 },
    { label: t("pulse.due"), title: t("ui.dueScope"), value: stats.expiringSoon, to: "/domains?status=due", warn: stats.expiringSoon > 0 },
    { label: t("pulse.jobsLabel"), value: stats.failedJobs, to: "/jobs?status=failed", warn: stats.failedJobs > 0 },
  ];
  const pick = (id: string) => {
    if (range && !range.includes(id)) setFilter("all");
    if (attention && !issues.some((item) => item.cert.id === id)) setFilter("all");
    setExpanded((prev) => ({ ...prev, [id]: true }));
    setPicked((prev) => ({ id, at: (prev?.at ?? 0) + 1 }));
  };

  return (
    <Page title={t("dashboard.title")} className="overview" actions={refreshButton}>
      {error && <RefreshWarning isFetching={isFetching} onRetry={() => void refetch()} />}
      <section className="pulse" data-tone={pulseTone}>
        <div className="pulse-head">
          <div className="pulse-status">
            <span className="pulse-mark" aria-hidden="true" />
            <div className="min-w-0">
              <h2>
                {open.length
                  ? openCount === 1
                    ? t("pulse.needsOne")
                    : t("pulse.needs", { count: openCount })
                  : t("pulse.clear")}
              </h2>
              <p>
                {open.length
                  ? open.map((p) => t(p.key, { count: p.count })).join(t("ui.listSep"))
                  : next
                    ? t("pulse.clearDetail", { domain: next.domain, days: next.daysRemaining ?? 0 })
                    : t("pulse.clearEmpty")}
              </p>
            </div>
          </div>
          <dl className="pulse-stats">
            {stats4.map((item) => (
              <Link to={item.to} key={item.to} title={item.title} data-warn={item.warn || undefined}>
                <dt>{item.label}</dt>
                <dd className="tabular">
                  {item.value}
                  {item.suffix !== undefined && <small>/{item.suffix}</small>}
                </dd>
              </Link>
            ))}
          </dl>
        </div>
        <div className="pulse-chart">
          <header>
            <h3>{t("runway.title")}</h3>
            {automation && (
              <p
                title={
                  automation.lastCheckAt
                    ? t("dashboard.lastCheck", { time: formatRelative(automation.lastCheckAt) })
                    : t("dashboard.waitingScheduler")
                }
              >
                {t("pulse.automation", {
                  interval: formatInterval(automation.checkIntervalSeconds),
                  days: automation.renewDays,
                })}
                {automation.lastCheckAt && (
                  <span className="hidden sm:inline">
                    {t("ui.listSep")}
                    {t("pulse.lastCheck", { time: formatRelative(automation.lastCheckAt) })}
                  </span>
                )}
              </p>
            )}
          </header>
          <RunwayChart
            certificates={enabled}
            forecast={forecast}
            rollouts={plans}
            asOf={dataUpdatedAt}
            renewDays={automation?.renewDays}
            selected={range?.end}
            onSelect={(end) => setFilter(filter === end ? "all" : end)}
            onPick={pick}
          />
        </div>
      </section>
      <section className="ledger" id="certificate-ledger">
        <div className="ledger-title">
          <h2>{t("ui.inventory")}</h2>
          <div className="ledger-tabs">
            <button aria-pressed={filter === "all"} onClick={() => setFilter("all")}>
              {t("ui.all")} {enabled.length}
            </button>
            <button aria-pressed={attention} onClick={() => setFilter("attention")}>
              {t("ui.attention")} {issues.length}
            </button>
          </div>
          <Link className="ledger-link" to="/domains">
            {t("dashboard.viewAll")}
          </Link>
        </div>
        {range && (
          <div className="active-window">
            <span role="status">
              {t("ui.filterRange", {
                start: format(addDays(dataUpdatedAt, range.start), "MM/dd"),
                end: format(addDays(dataUpdatedAt, range.end), "MM/dd"),
                count: visible.length,
              })}
            </span>
            <button onClick={() => setFilter("all")}>
              {t("ui.clearFilters")}
              <X size={14} />
            </button>
          </div>
        )}
        <div className="ledger-row ledger-head" aria-hidden="true">
          <span>{t("table.domain")}</span>
          <span>{t("ui.expiresAt")}</span>
          <span>{t("ui.validity")}</span>
          <span>{t("ops.rollout")}</span>
          <span>TLS</span>
          <span />
        </div>
        <div className="ledger-body" key={filter} ref={ledgerRef}>
          {visible.map(({ cert, plan, blocked }) => {
            const days = cert.daysRemaining;
            const tone = cert.status === "error" ? "danger" : expiryTone(days);
            const open = expanded[cert.id] ?? blocked;
            const state = plan?.failed.length
              ? t("ui.failedNodes", { count: plan.failed.length })
              : plan?.paused
                ? t("ops.paused")
                : plan?.wave
                  ? t("ops.wave", { wave: plan.wave, waves: plan.waves })
                  : plan?.held.length
                    ? t("nodeDetail.paused")
                    : plan
                      ? t("ops.done")
                      : t("ui.unassigned");
            return (
              <article
                key={cert.id}
                className="ledger-item"
                data-cert={cert.id}
                data-tone={tone}
              >
                {/* Keyed by pick count so picking the same row again replays the highlight. */}
                {picked?.id === cert.id && <span key={picked.at} className="row-flash" aria-hidden="true" />}
                <button
                  className="ledger-row ledger-button"
                  aria-expanded={open}
                  aria-controls={`row-${cert.id}`}
                  onClick={() => setExpanded((prev) => ({ ...prev, [cert.id]: !open }))}
                >
                  <span className="domain-name" title={cert.domain}>
                    <i className="domain-tone" aria-hidden="true" />
                    <span className="truncate">{cert.domain}</span>
                  </span>
                  <span className="expiry-date tabular">
                    {cert.expiresAt ? format(new Date(cert.expiresAt), "yyyy-MM-dd") : t("dashboard.notIssued")}
                  </span>
                  <span className={cn("expiry-text tabular", toneText[tone])}>
                    {cert.status === "error" || days === null
                      ? statusLabel(cert.status)
                      : days < 0
                        ? t("status.expired")
                        : t("common.daysLeft", { days })}
                  </span>
                  <span className={cn("deploy-count tabular", blocked && "text-destructive")}>
                    {plan && plan.total > 0 ? `${plan.completed}/${plan.total}` : "—"}{" "}
                    <small className={blocked ? "deploy-alert" : ""}>{state}</small>
                  </span>
                  <span className="tls-count tabular">
                    {plan?.total ? (
                      <>
                        {plan.verified === plan.total ? (
                          <ShieldCheck size={16} className="text-success" />
                        ) : (
                          <Shield size={16} />
                        )}
                        <span className="sr-only">{t("ops.verified", { count: plan.verified })}</span>
                        <span aria-hidden="true">
                          {plan.verified}/{plan.total}
                        </span>
                      </>
                    ) : (
                      "—"
                    )}
                  </span>
                  <ChevronDown size={15} className="fold-icon" />
                </button>
                <div className="row-fold" id={`row-${cert.id}`} aria-hidden={!open} inert={!open}>
                  <div>
                    <div className="row-inner">
                      {plan && <span className="lg:hidden">{t("ops.verified", { count: plan.verified })}</span>}
                      {plan &&
                        [...new Set([...plan.failed, ...plan.held, ...plan.waiting])].map((id) => {
                          const node = nodeById.get(id);
                          const issue = plan.failed.includes(id)
                            ? "ops.failed"
                            : plan.held.includes(id)
                              ? "ops.held"
                              : !node?.isOnline
                                ? "ops.offline"
                                : "ops.waiting";
                          return (
                            <Link
                              key={id}
                              to={`/nodes/${id}`}
                              className={issue === "ops.failed" ? "text-destructive" : "text-primary"}
                            >
                              {node?.name ?? id} · {t(issue)}
                            </Link>
                          );
                        })}
                      <Link className="ml-auto text-primary" to={`/domains?q=${encodeURIComponent(cert.domain)}`}>
                        {t("ui.openDomain")}
                      </Link>
                    </div>
                  </div>
                </div>
              </article>
            );
          })}
          {!visible.length && (
            <EmptyState
              icon={Globe}
              title={t(range ? "ui.windowEmpty" : attention ? "ui.clear" : "dashboard.noDomains")}
              action={
                filter === "all" && (
                  <Link className="text-primary" to="/domains">
                    {t("nav.domains")}
                  </Link>
                )
              }
            />
          )}
        </div>
        <footer className="ledger-foot">
          <span>{range ? t("ui.scope") : t("ui.summary", { healthy, total: enabled.length })}</span>
          {automation && automation.pendingDeployments > 0 && (
            <Link className="text-primary" to="/jobs">
              {t("dashboard.pendingDeployments", { count: automation.pendingDeployments })}
            </Link>
          )}
        </footer>
      </section>
      <div className="lower-grid grid items-start gap-6 lg:grid-cols-[1.2fr_1fr]">
        <Card className="gap-2">
          <CardHeader>
            <CardTitle>{t("dashboard.nodeHealth")}</CardTitle>
            <CardAction>
              <Link to="/nodes" className="text-sm font-medium text-primary underline-offset-4 hover:underline">
                {t("dashboard.viewAll")}
              </Link>
            </CardAction>
          </CardHeader>
          <CardContent className="px-0">
            {nodes.length === 0 ? (
              <EmptyState icon={Server} title={t("dashboard.noNodes")} />
            ) : (
              <ul className="max-h-80 divide-y divide-border/70 overflow-y-auto">
                {[...nodes]
                  .sort((a, b) => Number(a.isOnline) - Number(b.isOnline))
                  .map((node) => (
                    <li key={node.id}>
                      <Link
                        to={`/nodes/${node.id}`}
                        className="flex items-center gap-4 px-5 py-3 transition-colors hover:bg-muted/40"
                      >
                        <div className="min-w-0 flex-1">
                          <p className="truncate font-medium">{node.name}</p>
                          <p className="mt-0.5 font-mono text-xs text-muted-foreground">
                            {node.ip || t("nodes.waitingHeartbeat")}
                          </p>
                        </div>
                        <span className="hidden text-xs text-muted-foreground sm:block">
                          {node.isOnline
                            ? node.lastHeartbeatAt
                              ? t("nodes.lastHeartbeatAt", { time: formatRelative(node.lastHeartbeatAt) })
                              : t("common.never")
                            : node.offlineAt
                              ? t("nodes.offlineSince", { time: formatRelative(node.offlineAt) })
                              : t("common.never")}
                        </span>
                        <StatusBadge status={node.isOnline ? "online" : "offline"} live={node.isOnline}>
                          {node.isOnline ? t("status.online") : t("status.offline")}
                        </StatusBadge>
                      </Link>
                    </li>
                  ))}
              </ul>
            )}
          </CardContent>
        </Card>
        <Card className="gap-2 ">
          <CardHeader>
            <CardTitle className="flex items-center gap-2">{t("dashboard.liveEvents")}</CardTitle>
          </CardHeader>
          <CardContent className="max-h-80 overflow-y-auto px-0">
            {visibleEvents.length === 0 ? (
              <EmptyState title={t("dashboard.waitingEvents")} />
            ) : (
              <ol className="px-5">
                {visibleEvents.map((evt) => (
                  <li
                    key={evt.id}
                    className={cn(
                      "relative -mx-2 rounded-md px-2 pb-4 pl-7 last:pb-1",
                      "before:absolute before:top-3 before:bottom-0 before:left-[0.9rem] before:w-px before:bg-border last:before:hidden",
                      liveIds.has(evt.id) && "event-enter",
                    )}
                  >
                    <span
                      className={cn(
                        "absolute top-1.5 left-[0.7rem] size-[7px] rounded-full ring-4 ring-card",
                        eventDot[evt.level],
                      )}
                      aria-hidden="true"
                    />
                    <p className="text-sm leading-snug break-words">{evt.message}</p>
                    <p className="mt-1 text-xs text-muted-foreground">
                      {eventTypeLabel(evt.type)}
                      <span className="mx-1.5 text-border">|</span>
                      {formatRelative(evt.createdAt)}
                    </p>
                  </li>
                ))}
              </ol>
            )}
          </CardContent>
        </Card>
      </div>
    </Page>
  );
}
