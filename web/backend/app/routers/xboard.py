from __future__ import annotations

import asyncio
import base64
import json
import re
import subprocess
import tempfile
import time
from contextlib import closing
from datetime import timedelta
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Request

from ..db import Database, dumps
from ..deps import get_db, get_event_hub
from ..events import EventHub
from ..jobs import insert_running_job
from ..timeutil import parse_iso, to_iso, utc_now

router = APIRouter(prefix="/api/integrations/xboard", include_in_schema=False)
SIGNATURE_TTL = 60
RECENT_COMMAND_WINDOW = timedelta(seconds=2 * SIGNATURE_TTL)


def authorize(request: Request, node_id: str) -> str:
    config = request.app.state.config.runtime_config_dir / "xboard-deploy"
    public_key = config / "public.pem"
    timestamp = request.headers.get("X-Xboard-Time", "")
    encoded = request.headers.get("X-Xboard-Signature", "")
    if (
        not re.fullmatch(r"n_[a-f0-9]{32}", node_id)
        or not public_key.is_file()
        or not re.fullmatch(r"[0-9]{10}", timestamp)
        or len(encoded) > 1024
    ):
        raise HTTPException(403, "Xboard deployment is unauthorized")
    if abs(int(time.time()) - int(timestamp)) > SIGNATURE_TTL:
        raise HTTPException(403, "Xboard deployment is unauthorized")

    message = f"{request.method}\n{request.url.path}\n{timestamp}".encode("ascii")
    try:
        signature = base64.b64decode(encoded, validate=True)
        with tempfile.NamedTemporaryFile() as signature_file:
            signature_file.write(signature)
            signature_file.flush()
            verified = subprocess.run(
                ["openssl", "dgst", "-sha256", "-verify", public_key, "-signature", signature_file.name],
                input=message, capture_output=True, timeout=2,
            ).returncode == 0
        targets = json.loads((config / "targets.json").read_text()) if verified else {}
    except (OSError, ValueError, subprocess.SubprocessError):
        targets = {}
    domain = targets.get(node_id) if isinstance(targets, dict) else None
    if not isinstance(domain, str) or not domain:
        raise HTTPException(403, "Xboard deployment is unauthorized")
    return domain


def _rollout_turn(request: Request, db: Database, node_id: str, domain: str) -> bool:
    """Whether this node is in the wave the staged rollout is currently deploying."""
    from ..node_presence import online_node_ids
    from ..routers.admin import _settings
    from ..scheduler import rollout_plan

    size = _settings(db)["node"]["batchSize"]
    for plan in rollout_plan(db, size, online_node_ids(db, request.app.state.config)):
        if plan["domain"] == domain:
            return node_id in plan["waiting"] and node_id not in plan["deferred"]
    return False


@router.api_route("/deployments/{node_id}", methods=["GET", "POST"])
async def deployment(
    node_id: str,
    request: Request,
    db: Database = Depends(get_db),
    event_hub: EventHub = Depends(get_event_hub),
) -> dict:
    domain = await asyncio.to_thread(authorize, request, node_id)
    submit = request.method == "POST"
    now = utc_now()
    turn = await asyncio.to_thread(_rollout_turn, request, db, node_id, domain)
    with closing(db.connect()) as conn, conn:
        if submit:
            conn.execute("BEGIN IMMEDIATE")
        target = conn.execute(
            """
            SELECT n.name, a.rollback_sha256, a.deployed_sha256, d.id AS domain_id, d.cert_sha256,
                   d.expires_at, d.enabled,
                   EXISTS (SELECT 1 FROM node_assignments p
                           WHERE p.domain_id = d.id AND p.paused_release = d.cert_sha256) AS release_paused
            FROM node_assignments a JOIN domains d ON a.domain_id = d.id
            JOIN nodes n ON n.id = a.node_id
            WHERE a.node_id = ? AND d.domain = ?
            """,
            (node_id, domain),
        ).fetchone()
        if target is None:
            return {"state": "unassigned", "domain": domain}
        # Xboard may only speed up a deployment the rollout already allows, never skip it.
        if target["rollback_sha256"] or target["release_paused"]:
            return {"state": "paused", "domain": domain}
        expiry = parse_iso(target["expires_at"])
        if not target["enabled"] or not target["cert_sha256"] or expiry is None or expiry <= now:
            return {"state": "unavailable", "domain": domain}
        if target["deployed_sha256"] != target["cert_sha256"] and not turn:
            return {"state": "waiting", "domain": domain}

        latest = conn.execute(
            """
            SELECT status, created_at, completed_at
            FROM node_commands
            WHERE node_id = ? AND type = 'sync_domains'
              AND json_valid(payload_json) AND json_extract(payload_json, '$.source') = 'xboard'
              AND json_extract(payload_json, '$.domainIds[0]') = ?
            AND json_extract(payload_json, '$.certSha256') = ?
            ORDER BY created_at DESC LIMIT 1
            """,
            (node_id, target["domain_id"], target["cert_sha256"]),
        ).fetchone()
        if not submit or (latest and (
            latest["status"] == "pending"
            or (parse_iso(latest["created_at"]) or now) >= now - RECENT_COMMAND_WINDOW
        )):
            return {
                "state": latest["status"] if latest else "ready",
                "domain": domain,
                "at": latest["completed_at"] if latest else None,
                "retryAt": to_iso((parse_iso(latest["created_at"]) or now) + RECENT_COMMAND_WINDOW) if latest else None,
            }

        at = to_iso(now)
        domain_ids = [target["domain_id"]]
        job_id = insert_running_job(
            conn, "deploy", node_id, target["name"],
            f"[INFO] Xboard requested deployment of {domain}; waiting for the node agent.\n",
        )
        command_id = f"cmd_{uuid4().hex}"
        # Linking the command lets the rollout view track it and a renewal withdraw it.
        conn.execute("UPDATE node_assignments SET deploy_command_id=? WHERE node_id=? AND domain_id=?",
                     (command_id, node_id, target["domain_id"]))
        conn.execute(
            """
            INSERT INTO node_commands (id, node_id, job_id, type, payload_json, status, created_at, updated_at)
            VALUES (?, ?, ?, 'sync_domains', ?, 'pending', ?, ?)
            """,
            (command_id, node_id, job_id, dumps({
                "jobId": job_id, "requestedAt": at, "source": "xboard",
                "domainIds": domain_ids, "domainNames": [domain], "certSha256": target["cert_sha256"],
            }), at, at),
        )
    event_hub.publish(
        "job_started", "info", f"Xboard queued certificate deployment for {target['name']}",
        {"nodeId": node_id, "jobId": job_id, "commandType": "sync_domains", "domainIds": domain_ids},
    )
    return {"state": "pending", "domain": domain, "at": None}
