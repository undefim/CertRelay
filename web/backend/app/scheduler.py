"""Reconcile enabled certificates and node assignments without external cron."""
from __future__ import annotations

import asyncio
import fcntl
import logging
from collections import defaultdict
from datetime import timedelta
from math import ceil

from fastapi import HTTPException

from .db import Database, merged_settings, loads_object
from .telegram import send_telegram_message
from .jobs import AcmeBusyError, JobDomainMissingError, append_log, create_job, finish_job, recover_stale_jobs
from .live_ops import cleanup_bundle, mark_domain_error, run_domain_script, update_domain_state
from .node_presence import online_node_ids
from .timeutil import iso_now, parse_iso, to_iso, utc_now

logger = logging.getLogger("ssl_sync.scheduler")


async def reconcile(app) -> None:
    db, hub = app.state.db, app.state.event_hub
    recover_stale_jobs(db, hub)
    settings_row = db.query_one("SELECT value FROM app_settings WHERE key = 'settings'")
    settings = merged_settings(settings_row["value"] if settings_row else None)
    renew_days = int(settings["acme"]["defaultRenewDays"])
    horizon = utc_now() + timedelta(days=renew_days)
    stalled = paused_releases_near_expiry(db, horizon)
    for row in db.query_all("SELECT * FROM domains WHERE enabled = 1 ORDER BY domain"):
        expiry = parse_iso(row.get("expires_at"))
        if expiry and expiry > horizon and row.get("cert_sha256") and row["id"] not in stalled:
            continue
        recent = db.query_one("SELECT started_at FROM jobs WHERE target_id = ? AND type IN ('issue', 'renew') ORDER BY created_at DESC LIMIT 1", (row["id"],))
        last_attempt = parse_iso(recent["started_at"]) if recent else None
        if last_attempt and last_attempt > utc_now() - timedelta(hours=1):
            continue
        try:
            reason = ("[INFO] Automatic renewal: the current release is paused and nodes still on the "
                      "previous certificate are close to expiry\n") if row["id"] in stalled else "[INFO] Automatic certificate renewal\n"
            job = create_job(db, hub, "renew", row["id"], row["domain"], reason, required_domains=[row["id"]])
        except AcmeBusyError:
            break
        except JobDomainMissingError:
            continue
        bundle = None
        try:
            # The configured expiry threshold, rather than acme.sh's own schedule,
            # decides when renewal is due.
            bundle = await run_domain_script(app.state.config, db, row["id"], force_reissue=True,
                                             line_logger=lambda line: append_log(db, job["id"], line))
            update_domain_state(db, row["id"], bundle, mark_issued=True, mark_synced=True)
            finish_job(db, hub, job["id"])
        except asyncio.CancelledError:
            finish_job(db, hub, job["id"], "failed", "Service stopped during renewal")
            raise
        except Exception as exc:
            mark_domain_error(db, row["id"], str(exc))
            append_log(db, job["id"], f"[ERROR] {exc}")
            finish_job(db, hub, job["id"], "failed", str(exc))
        finally:
            cleanup_bundle(bundle)
    queue_deployments(app)


def paused_releases_near_expiry(db: Database, horizon) -> set[str]:
    """Domains whose release was rolled back while deployed certificates run out.

    A rollback pauses the release on every node until the next issuance. Without an early
    reissue, nodes still serving the previous certificate would simply expire.
    """
    rows = db.query_all("""
        SELECT a.domain_id, a.expires_at FROM node_assignments a JOIN domains d ON d.id = a.domain_id
        WHERE d.enabled = 1 AND a.expires_at IS NOT NULL AND EXISTS (
            SELECT 1 FROM node_assignments p WHERE p.domain_id = d.id AND p.paused_release = d.cert_sha256)
    """)
    return {row["domain_id"] for row in rows if (parse_iso(row["expires_at"]) or horizon) < horizon}


async def check_expiry(app) -> None:
    db = app.state.db
    settings = db.query_one("SELECT value FROM app_settings WHERE key='settings'")
    telegram = merged_settings(settings["value"] if settings else None)["telegram"]
    can_send = bool(telegram["botToken"] and telegram["chatId"])
    if not can_send:
        # Without Telegram the dashboard event is the notification. Never replay these later.
        db.execute("UPDATE expiry_alerts SET notified=1 WHERE notified=0")
    now = utc_now()
    rows = db.query_all("""
        SELECT id, domain, cert_sha256 AS digest, expires_at, NULL AS node_id, NULL AS node_name FROM domains
        WHERE enabled=1 AND cert_sha256 IS NOT NULL
        UNION ALL
        SELECT d.id, d.domain, a.deployed_sha256, a.expires_at, a.node_id, n.name
        FROM node_assignments a JOIN domains d ON d.id=a.domain_id JOIN nodes n ON n.id=a.node_id
        WHERE d.enabled=1 AND a.deployed_sha256 IS NOT NULL AND a.deployed_sha256 <> d.cert_sha256
    """)
    alerts = {(r["domain_id"], r["digest"], r["threshold"]): r for r in db.query_all("SELECT * FROM expiry_alerts")}
    for row in rows:
        expiry = parse_iso(row["expires_at"])
        if expiry is None:
            continue
        days = ceil((expiry - now).total_seconds() / 86400)
        threshold = next((limit for limit in (0, 1, 3, 7, 14, 30) if days <= limit), None)
        if threshold is None:
            continue
        scope = row["node_id"] or ""
        key = (row["id"], f"{scope}:{row['digest']}", threshold)
        prior = alerts.get(key)
        if prior and (prior["notified"] or (parse_iso(prior["retry_at"]) or now) > now):
            continue
        label = "已过期" if days <= 0 else f"将在 {days} 天内到期"
        name = row["domain"] + (f"（节点 {row['node_name'] or scope}）" if scope else "")
        message = f"{name} 的证书{label}（{to_iso(expiry)}）"
        if not prior:
            app.state.event_hub.publish("cert_expiring", "error" if threshold <= 3 else "warning",
                                        message, {"domainId": row["id"], "nodeId": scope, "threshold": threshold})
            db.execute("INSERT OR IGNORE INTO expiry_alerts(domain_id,digest,threshold,notified) VALUES(?,?,?,?)",
                       (*key, 0 if can_send else 1))
        if not can_send:
            continue
        try:
            await asyncio.to_thread(send_telegram_message, telegram["botToken"], telegram["chatId"], message)
        except Exception:
            logger.warning("Expiry notification failed for %s, will retry", name)
            db.execute("UPDATE expiry_alerts SET retry_at=? WHERE domain_id=? AND digest=? AND threshold=?",
                       (to_iso(now + timedelta(minutes=15)), *key))
        else:
            db.execute("UPDATE expiry_alerts SET notified=1 WHERE domain_id=? AND digest=? AND threshold=?", key)


def rollout_plan(db: Database, size: int, online: set[str] | None = None):
    """Use the same cohort boundaries for the scheduler and the operator view.

    When ``online`` is given, offline nodes are left out of the waves so one unreachable
    canary cannot hold every other node on the old certificate. They are reported as
    ``deferred`` and rejoin the rollout as soon as they send a heartbeat again.
    """
    rows = db.query_all("""
        SELECT a.*, d.domain, d.last_issued_at, c.status AS command_status
        FROM node_assignments a JOIN domains d ON d.id=a.domain_id
        LEFT JOIN node_commands c ON c.id=a.deploy_command_id
        WHERE d.enabled=1 AND a.desired_sha256 IS NOT NULL
        ORDER BY a.domain_id, a.created_at, a.node_id
    """)
    deleted = {}
    for command in db.query_all("""SELECT node_id, payload_json, completed_at FROM node_commands
            WHERE type='delete_domains' AND status='completed' ORDER BY completed_at"""):
        for domain_id in loads_object(command["payload_json"]).get("domainIds", []):
            deleted[command["node_id"], domain_id] = parse_iso(command["completed_at"])
    by_domain = defaultdict(list)
    for row in rows:
        removed = deleted.get((row["node_id"], row["domain_id"]))
        issued = parse_iso(row["last_issued_at"])
        deployed = parse_iso(row["last_deploy_at"])
        if removed and (not issued or issued <= removed) and (not deployed or deployed <= removed):
            continue
        by_domain[row["domain_id"]].append(row)

    for domain_id, assignments in by_domain.items():
        paused = any(a["paused_release"] == a["desired_sha256"] for a in assignments)
        held = [a for a in assignments if a["rollback_sha256"]]
        active = [a for a in assignments if not a["rollback_sha256"]]
        live = [a for a in active if online is None or a["node_id"] in online]

        def unfinished(a):
            return (a["status"] != "synced"
                    or a["deployed_sha256"] != a["desired_sha256"]
                    or a["tls_verified"] == 0
                    or (a["deploy_command_id"] and a["command_status"] != "completed"))

        deferred = [a for a in active if online is not None and a["node_id"] not in online and unfinished(a)]
        waves = [live[:1]] + [live[i:i+size] for i in range(1, len(live), size)] if live else []
        outstanding = [[a for a in wave if unfinished(a)] for wave in waves]
        current = next((i for i, group in enumerate(outstanding) if group), None)
        waiting = outstanding[current] if current is not None else []
        yield {
            "domainId": domain_id, "domain": assignments[0]["domain"],
            "total": len(active), "completed": len(active) - sum(map(len, outstanding)) - len(deferred),
            "wave": current + 1 if current is not None else None, "waves": len(waves),
            "paused": paused, "held": [a["node_id"] for a in held],
            "waiting": [a["node_id"] for a in waiting + deferred],
            "deferred": [a["node_id"] for a in deferred],
            "failed": [a["node_id"] for a in waiting if a["status"] == "error"
                       or a["tls_verified"] == 0 or a["command_status"] == "failed"],
            "verified": sum(a["tls_verified"] == 1 and a["deployed_sha256"] == a["desired_sha256"] for a in active),
        }


def queue_deployments(app) -> None:
    from .routers.admin import _queue_node_command, _settings

    db = app.state.db
    size = _settings(db)["node"]["batchSize"]
    pending = {r["node_id"] for r in db.query_all("SELECT DISTINCT node_id FROM node_commands WHERE status='pending'")}
    grouped = defaultdict(list)
    for plan in rollout_plan(db, size, online_node_ids(db, app.state.config)):
        if not plan["paused"]:
            for node_id in plan["waiting"]:
                if node_id not in pending and node_id not in plan["deferred"]:
                    grouped[node_id].append(plan["domainId"])
    for node_id, ids in grouped.items():
        latest = db.query_one("SELECT updated_at, status FROM node_commands WHERE node_id = ? ORDER BY created_at DESC LIMIT 1", (node_id,))
        last = parse_iso(latest["updated_at"]) if latest else None
        if latest and latest["status"] == "failed" and last and last > utc_now() - timedelta(minutes=5):
            continue
        try:
            _queue_node_command(db, app.state.event_hub, node_id, "sync_domains", ids, automatic=True)
        except HTTPException as exc:
            if exc.status_code != 409:
                raise


def prune_history(db: Database, event_days: int, job_days: int) -> None:
    now = utc_now()
    with db.connect() as conn:
        conn.execute("DELETE FROM admin_audit WHERE created_at < ?", (to_iso(now - timedelta(days=event_days)),))
        conn.execute("DELETE FROM events WHERE created_at < ?", (to_iso(now - timedelta(days=event_days)),))
        conn.execute(
            "DELETE FROM events WHERE type = 'node_heartbeat' AND created_at < ?",
            (to_iso(now - timedelta(days=1)),),
        )
        conn.execute(
            """
            DELETE FROM jobs WHERE status <> 'running' AND COALESCE(ended_at, updated_at) < ?
              AND NOT EXISTS (SELECT 1 FROM node_commands WHERE job_id = jobs.id AND status = 'pending')
            """,
            (to_iso(now - timedelta(days=job_days)),),
        )


async def scheduled_backup(app):
    from .recovery import run_backup
    try:
        result = await asyncio.to_thread(run_backup, app.state.config, app.state.db)
        if result and result.get("error"):
            app.state.event_hub.publish("backup_failed", "error", "Master 加密备份失败，15 分钟后重试", {"error": result["error"]})
    except BlockingIOError:
        pass
    except Exception:
        logger.exception("Snapshot task failed")


async def run_scheduler(app) -> None:
    # One owner per database, including multi-worker deployments.
    with open(str(app.state.config.db_path) + ".scheduler.lock", "a") as lock:
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                await asyncio.sleep(30)
                continue
            break
        backup = None
        alerts = None
        renewal = None
        next_prune = 0.0
        clock = asyncio.get_running_loop().time
        try:
            while True:
                try:
                    app.state.scheduler_last_check = iso_now()
                    # Run the watchdog even while ACME renewal is still busy.
                    recover_stale_jobs(app.state.db, app.state.event_hub)
                    queue_deployments(app)
                    if alerts is None or alerts.done():
                        if alerts is not None and alerts.exception():
                            logger.warning("Expiry check failed, retrying")
                        alerts = asyncio.create_task(check_expiry(app))
                    config = app.state.config
                    if getattr(config, "backup_recipient", "") and (backup is None or backup.done()):
                        backup = asyncio.create_task(scheduled_backup(app))
                    if clock() >= next_prune:
                        prune_history(app.state.db, config.event_retention_days, config.job_retention_days)
                        next_prune = clock() + 3600
                    if renewal is None or renewal.done():
                        if renewal is not None:
                            try:
                                renewal.result()
                            except Exception:
                                logger.exception("Automatic renewal failed; retrying")
                        renewal = asyncio.create_task(reconcile(app))
                except Exception:
                    logger.exception("Automatic reconciliation failed; retrying on next tick")
                await asyncio.sleep(30)
        finally:
            if backup is not None:
                await asyncio.gather(backup, return_exceptions=True)
            if alerts is not None:
                alerts.cancel()
                await asyncio.gather(alerts, return_exceptions=True)
            if renewal is not None:
                renewal.cancel()
                try:
                    await renewal
                except asyncio.CancelledError:
                    pass
                except Exception:
                    logger.exception("Renewal failed during shutdown")
