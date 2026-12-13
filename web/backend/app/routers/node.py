from __future__ import annotations

import asyncio
import hmac
import io
import ipaddress
import json
import logging
import tarfile
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import PlainTextResponse, Response
from fastapi.security import HTTPBasic, HTTPBasicCredentials

from ..agent_release import build_agent_bundle, latest_agent_version, needs_legacy_certificate_gateway, node_asset_dir
from ..db import Database, loads_object, merged_settings
from ..deps import get_db, get_event_hub
from ..events import EventHub
from ..jobs import append_log, finish_job, recover_stale_jobs
from ..live_ops import cleanup_bundle, extract_domain_bundle
from ..schemas import NodeCommandAck, NodeHeartbeat, NodeReport
from ..security import create_signed_token, hash_secret, require_node, verify_signed_token
from ..serializers import public_assignment
from ..telegram import send_telegram_message
from ..timeutil import iso_now, utc_now

router = APIRouter(prefix="/api/node/v1", tags=["node"])
bootstrap_router = APIRouter(tags=["node"])
logger = logging.getLogger("ssl_sync.node")
LEGACY_GATEWAY_END = datetime(2027, 3, 2, tzinfo=timezone.utc)
LEGACY_GATEWAY_TOKEN_TTL = 3600
legacy_basic = HTTPBasic()


@bootstrap_router.get("/api/agent.sh", include_in_schema=False)
async def download_agent_script(request: Request, db: Database = Depends(get_db)) -> PlainTextResponse:
    master_url = _resolve_public_base_url(request, db)
    asset_dir = _node_asset_dir()
    agent_script = (asset_dir / "cert-node-agent.sh").read_text(encoding="utf-8")
    pull_script = (asset_dir / "cert-node-pull.sh").read_text(encoding="utf-8")
    service_unit = (asset_dir / "cert-puller.service").read_text(encoding="utf-8")
    timer_unit = (asset_dir / "cert-puller.timer").read_text(encoding="utf-8")
    key_path = request.app.state.config.runtime_config_dir / "agent-signing" / "public.pem"
    public_key = key_path.read_text(encoding="ascii") if key_path.is_file() else ""
    content = _render_agent_installer(master_url, agent_script, pull_script, service_unit, timer_unit, public_key)
    return PlainTextResponse(content, media_type="text/x-shellscript; charset=utf-8")


@router.post("/heartbeat")
async def heartbeat(
    payload: NodeHeartbeat,
    request: Request,
    node: dict[str, Any] = Depends(require_node),
    db: Database = Depends(get_db),
    event_hub: EventHub = Depends(get_event_hub),
) -> dict[str, Any]:
    reported_ip = _normalize_ip(payload.ip)
    observed_ip = _observed_client_ip(request)
    ip = reported_ip or observed_ip or node.get("ip") or ""
    cert_dir = payload.certDir or node.get("cert_dir") or "/etc/nginx/ssl"
    now = iso_now()
    db.execute(
        """
        UPDATE nodes
        SET ip = ?, cert_dir = ?, is_online = 1, last_heartbeat_at = ?,
            agent_version = COALESCE(NULLIF(?, ''), agent_version),
            agent_has_upgrade_key = COALESCE(?, agent_has_upgrade_key), updated_at = ?
        WHERE id = ?
        """,
        (ip, cert_dir, now, payload.version or "", payload.hasUpgradeKey, now, node["id"]),
    )
    event_hub.publish(
        "node_heartbeat",
        "info",
        f"Heartbeat received from {node['name']}",
        {"nodeId": node["id"], "ip": ip, "version": payload.version},
    )
    logger.info(
        "node heartbeat node_id=%s node=%s ip=%s source=%s version=%s",
        node["id"],
        node["name"],
        ip or "unknown",
        "reported" if reported_ip else "observed",
        payload.version or "unknown",
    )
    return {"success": True, "serverTime": now}


@router.get("/agent/bundle")
async def agent_bundle(request: Request, _node: dict[str, Any] = Depends(require_node)) -> Response:
    version = latest_agent_version()
    try:
        payload = await asyncio.to_thread(build_agent_bundle, request.app.state.config.runtime_config_dir / "agent-signing")
    except ValueError as exc:
        raise HTTPException(status_code=503, detail={"error": str(exc)}) from exc
    return Response(
        content=payload,
        media_type="application/gzip",
        headers={"Content-Disposition": f'attachment; filename="cert-node-agent-{version}.tar.gz"'},
    )


@router.get("/assignments")
async def assignments(
    request: Request, response: Response,
    node: dict[str, Any] = Depends(require_node), db: Database = Depends(get_db),
) -> dict[str, Any]:
    rows = db.query_all(
        """
        SELECT a.*, d.domain
        FROM node_assignments a
        JOIN domains d ON d.id = a.domain_id
        WHERE a.node_id = ?
        ORDER BY d.domain
        """,
        (node["id"],),
    )
    payload = {
        "nodeId": node["id"],
        "assignments": [public_assignment(row) for row in rows],
    }
    if _legacy_gateway_enabled(node):
        token = create_signed_token(
            request.app.state.config, node["id"], "legacy-certificate",
            ttl_seconds=LEGACY_GATEWAY_TOKEN_TTL,
            extra={"binding": hash_secret(node["token_hash"])},
        )
        response.headers["Cache-Control"] = "no-store"
        payload["webdav"] = {
            "url": f"{_resolve_public_base_url(request, db)}/api/node/v1/legacy-certificates",
            "auth": f"node:{token}",
        }
    return payload


def _legacy_gateway_enabled(node: dict[str, Any]) -> bool:
    return utc_now() < LEGACY_GATEWAY_END and needs_legacy_certificate_gateway(node.get("agent_version"))


@router.get("/legacy-certificates/{domain}/{filename}", include_in_schema=False)
async def legacy_certificate(
    domain: str,
    filename: str,
    request: Request,
    credentials: HTTPBasicCredentials = Depends(legacy_basic),
    db: Database = Depends(get_db),
) -> Response:
    access = verify_signed_token(request.app.state.config, credentials.password, "legacy-certificate")
    node = db.query_one("SELECT * FROM nodes WHERE id = ?", (access["sub"],)) if access else None
    if (credentials.username != "node" or not node or not _legacy_gateway_enabled(node)
            or not hmac.compare_digest(access.get("binding", ""), hash_secret(node["token_hash"]))):
        raise HTTPException(status_code=401, detail={"error": "Legacy certificate authorization expired or invalid"})

    assigned = _assigned_domain_for_node(db, node["id"], domain)
    suffix = filename.removeprefix(f"{domain}.") if filename.startswith(f"{domain}.") else ""
    headers = {"Cache-Control": "no-store"}
    if suffix == "sha256":
        return PlainTextResponse(f"{_certificate_digest(assigned)}\n", headers=headers)
    if suffix not in {"cer", "key"}:
        raise HTTPException(status_code=404, detail={"error": "Certificate file is not available"})
    async with _published_bundle(request, db, assigned) as bundle:
        content = bundle.chain_file.read_bytes() if suffix == "cer" else bundle.key_file.read_bytes()
    return Response(content, media_type="application/octet-stream", headers=headers)



@router.get("/commands")
async def commands(
    node: dict[str, Any] = Depends(require_node),
    db: Database = Depends(get_db),
    event_hub: EventHub = Depends(get_event_hub),
) -> dict[str, Any]:
    recover_stale_jobs(db, event_hub)
    rows = db.query_all(
        """
        SELECT * FROM node_commands
        WHERE node_id = ? AND status = 'pending'
        ORDER BY created_at ASC
        """,
        (node["id"],),
    )
    return {
        "nodeId": node["id"],
        "commands": [
            {
                "id": row["id"],
                "type": row["type"],
                "payload": loads_object(row.get("payload_json")),
                "createdAt": row["created_at"],
            }
            for row in rows
        ],
    }


@router.get("/certificates/{domain}/sha256")
async def certificate_sha256(
    domain: str,
    node: dict[str, Any] = Depends(require_node),
    db: Database = Depends(get_db),
) -> PlainTextResponse:
    assigned_domain = _assigned_domain_for_node(db, node["id"], domain)
    return PlainTextResponse(f"{_certificate_digest(assigned_domain)}\n")


def _certificate_digest(row: dict[str, Any]) -> str:
    sha256 = str(row.get("cert_sha256") or "").strip()
    if not sha256:
        raise HTTPException(status_code=404, detail={"error": "Certificate SHA256 is not available"})
    return sha256


@asynccontextmanager
async def _published_bundle(request: Request, db: Database, assigned_domain: dict[str, Any]):
    settings_row = db.query_one("SELECT value FROM app_settings WHERE key = 'settings'")
    settings = merged_settings(settings_row["value"] if settings_row else "{}")
    bundle = None
    try:
        bundle = await asyncio.to_thread(extract_domain_bundle, request.app.state.config, settings, assigned_domain["domain"])
        if not assigned_domain.get("cert_sha256") or bundle.sha256 != assigned_domain["cert_sha256"]:
            raise HTTPException(status_code=503, detail={"error": "Certificate is not published yet"})
        yield bundle
    except BlockingIOError as exc:
        raise HTTPException(status_code=503, detail={"error": "Certificate operation in progress; retry shortly"}) from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail={"error": "Certificate bundle is not available"}) from exc
    finally:
        cleanup_bundle(bundle)


@router.get("/certificates/{domain}/bundle")
async def certificate_bundle(
    domain: str,
    request: Request,
    node: dict[str, Any] = Depends(require_node),
    db: Database = Depends(get_db),
) -> Response:
    assigned_domain = _assigned_domain_for_node(db, node["id"], domain)
    async with _published_bundle(request, db, assigned_domain) as bundle:
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
            _add_bytes_to_archive(archive, "fullchain.pem", bundle.chain_file.read_bytes())
            _add_bytes_to_archive(archive, "privkey.pem", bundle.key_file.read_bytes())
            _add_bytes_to_archive(archive, "cert.sha256", f"{bundle.sha256}\n".encode("utf-8"))
        payload = buffer.getvalue()

    return Response(
        content=payload,
        media_type="application/gzip",
        headers={"Content-Disposition": f'attachment; filename="{domain}.tar.gz"', "Cache-Control": "no-store"},
    )


@router.post("/reports")
async def report(
    payload: NodeReport,
    node: dict[str, Any] = Depends(require_node),
    db: Database = Depends(get_db),
    event_hub: EventHub = Depends(get_event_hub),
) -> dict[str, bool]:
    now = iso_now()
    failed = 0
    first_error: str | None = None
    for item in payload.items:
        if item.status == "error":
            failed += 1
            if first_error is None and item.lastError:
                first_error = item.lastError
        db.execute(
            """
            UPDATE node_assignments
            SET backups_json = ?, deployed_sha256 = ?, tls_verified = ?, tls_checked_at = ?,
                status = CASE
                    WHEN ? = 'synced' AND COALESCE(rollback_sha256, desired_sha256, '') <> COALESCE(?, '') THEN 'pending'
                    ELSE ? END,
                expires_at = ?,
                last_error = ?,
                last_deploy_at = CASE
                    WHEN COALESCE(deployed_sha256, '') <> COALESCE(?, '')
                      OR COALESCE(status, '') <> COALESCE(?, '')
                      OR COALESCE(last_error, '') <> COALESCE(?, '')
                    THEN ?
                    ELSE last_deploy_at
                END,
                updated_at = ?
            WHERE node_id = ? AND domain_id = ?
            """,
            (
                json.dumps(item.backupSha256),
                item.deployedSha256,
                item.tlsVerified,
                now if item.tlsVerified is not None else None,
                item.status,
                item.deployedSha256,
                item.status,
                item.expiresAt,
                item.lastError,
                item.deployedSha256,
                item.status,
                item.lastError,
                now,
                now,
                node["id"],
                item.domainId,
            ),
        )

    db.execute(
        "UPDATE nodes SET last_error = ?, updated_at = ? WHERE id = ?",
        (first_error if failed else None, now, node["id"]),
    )

    if failed:
        event_hub.publish(
            "deploy_failed",
            "error",
            f"{failed} certificate deployment(s) failed on {node['name']}",
            {"nodeId": node["id"], "failed": failed},
        )
    else:
        event_hub.publish(
            "deploy_success",
            "success",
            f"Deployment report received from {node['name']}",
            {"nodeId": node["id"], "count": len(payload.items)},
        )
    return {"success": True}


@router.post("/commands/{command_id}/ack")
async def ack_command(
    command_id: str,
    payload: NodeCommandAck,
    node: dict[str, Any] = Depends(require_node),
    db: Database = Depends(get_db),
    event_hub: EventHub = Depends(get_event_hub),
) -> dict[str, Any]:
    recover_stale_jobs(db, event_hub)
    row = db.query_one("SELECT * FROM node_commands WHERE id = ? AND node_id = ?", (command_id, node["id"]))
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail={"error": "Command not found"})

    if row.get("status") != "pending":
        return {"success": True, "nodeId": node["id"], "commandId": command_id}

    now = iso_now()
    command_status = "failed" if payload.status == "failed" else "completed"
    with db.connect() as conn:
        changed = conn.execute("""
        UPDATE node_commands
        SET status = ?, acked_at = ?, completed_at = ?, last_error = ?, updated_at = ?
        WHERE id = ? AND status = 'pending'
        """,
        (command_status, now, now, payload.error, now, command_id)).rowcount
    if not changed:
        return {"success": True, "nodeId": node["id"], "commandId": command_id}

    if row.get("type") == "upgrade_agent" and payload.status != "failed":
        command_payload = loads_object(row.get("payload_json"))
        target_version = str(command_payload.get("targetVersion") or "").strip()
        if target_version:
            db.execute(
                "UPDATE nodes SET agent_version = ?, last_error = NULL, updated_at = ? WHERE id = ?",
                (target_version, now, node["id"]),
            )

    if row.get("job_id"):
        job = db.query_one("SELECT status FROM jobs WHERE id = ?", (row["job_id"],))
        if job and job.get("status") == "running":
            append_log(db, row["job_id"], f"[INFO] Node {node['name']} acknowledged command {command_id} ({row['type']}).")
            if payload.summary:
                for line in payload.summary.splitlines():
                    append_log(db, row["job_id"], f"[INFO] {line}")
            if payload.error:
                append_log(db, row["job_id"], f"[ERROR] {payload.error}")
            finish_job(
                db,
                event_hub,
                row["job_id"],
                status="failed" if payload.status == "failed" else "success",
                error=payload.error,
            )
            await _notify_node_command_result(db, event_hub, row, node, payload)

    return {"success": True, "nodeId": node["id"], "commandId": command_id}


def _node_asset_dir() -> Path:
    return node_asset_dir()


def _normalize_ip(value: str | None) -> str:
    candidate = str(value or "").strip().strip('"')
    if not candidate or candidate.lower() == "unknown":
        return ""
    if candidate.startswith("[") and "]" in candidate:
        candidate = candidate[1:candidate.index("]")]
    elif candidate.count(":") == 1 and "." in candidate:
        host, port = candidate.rsplit(":", 1)
        if port.isdigit():
            candidate = host
    try:
        return str(ipaddress.ip_address(candidate))
    except ValueError:
        return ""


def _observed_client_ip(request: Request) -> str:
    # Uvicorn resolves forwarding headers only for configured proxy peers.
    return _normalize_ip(request.client.host if request.client else "")


def _resolve_public_base_url(request: Request, db: Database) -> str:
    settings_row = db.query_one("SELECT value FROM app_settings WHERE key = 'settings'")
    settings = merged_settings(settings_row["value"] if settings_row else "{}")
    configured = str(settings.get("node", {}).get("publicBaseUrl") or "").strip().rstrip("/")
    if configured:
        return configured
    return str(request.base_url).rstrip("/")


def _render_agent_installer(
    master_url: str,
    agent_script: str,
    pull_script: str,
    service_unit: str,
    timer_unit: str,
    public_key: str = "",
) -> str:
    master_url_literal = _shell_quote(master_url)
    public_key_literal = _shell_quote(public_key)
    return f"""#!/usr/bin/env bash
set -euo pipefail

TOKEN=""
DEFAULT_MASTER_URL={master_url_literal}
MASTER_URL=""
CERT_DIR=""
CONFIG_FILE="/etc/default/cert-node"
PRESERVE_CONFIG=0
ALLOW_INSECURE=0
AGENT_PUBLIC_KEY={public_key_literal}
PUBLIC_KEY_FILE=""
ROTATE_PUBKEY=0
umask 077

usage() {{
    echo "Usage: bash -s -- [--token <node-token>] [--master-url <url>] [--cert-dir <path>] [--preserve-config] [--allow-insecure] [--agent-public-key <path>] [--rotate-pubkey]" >&2
}}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --token)
            TOKEN="${{2:-}}"
            shift 2
            ;;
        --master-url)
            MASTER_URL="${{2:-}}"
            shift 2
            ;;
        --cert-dir)
            CERT_DIR="${{2:-}}"
            shift 2
            ;;
        --preserve-config)
            PRESERVE_CONFIG=1
            shift
            ;;
        --agent-public-key)
            PUBLIC_KEY_FILE="${{2:?missing public-key path}}"
            shift 2
            ;;
        --rotate-pubkey)
            ROTATE_PUBKEY=1
            shift
            ;;
        --allow-insecure)
            ALLOW_INSECURE=1
            shift
            ;;
        -h|--help)
            usage
            exit 0
            ;;
        *)
            echo "Unknown argument: $1" >&2
            usage
            exit 1
            ;;
    esac
done

OLD_MASTER_URL=""
OLD_CERT_DIR=""
OLD_TOKEN=""
OLD_ALLOW_INSECURE=0
if [[ "${{PRESERVE_CONFIG}}" == 1 && -f "${{CONFIG_FILE}}" ]]; then
    # Read the trusted installed config in a child shell so it cannot replace CLI arguments.
    old_values="$(bash -ec '
        source "$1" >&2
        printf "OLD_MASTER_URL=%q\nOLD_CERT_DIR=%q\nOLD_TOKEN=%q\nOLD_ALLOW_INSECURE=%q\n" \
            "${{MASTER_URL:-}}" "${{CERT_BASE_DIR:-}}" "${{NODE_TOKEN:-}}" "${{ALLOW_INSECURE:-0}}"
    ' _ "${{CONFIG_FILE}}")"
    eval "${{old_values}}"
fi
MASTER_URL="${{MASTER_URL:-${{OLD_MASTER_URL:-${{DEFAULT_MASTER_URL}}}}}}"
CERT_DIR="${{CERT_DIR:-${{OLD_CERT_DIR:-/etc/ssl/certs/acme}}}}"
TOKEN="${{TOKEN:-${{OLD_TOKEN}}}}"

case "${{MASTER_URL}}" in
    https://?*) ;;
    http://?*)
        if [[ "${{ALLOW_INSECURE}}" != 1 ]]; then
            echo "Master URL must use HTTPS. For local testing, pass --allow-insecure explicitly." >&2
            exit 1
        fi
        ;;
    *)
        echo "Master URL must be an HTTPS URL." >&2
        exit 1
        ;;
esac

if [[ ${{EUID}} -ne 0 ]]; then
    echo "Please run this installer as root." >&2
    exit 1
fi

if [[ -z "${{TOKEN}}" ]]; then
    echo "Missing required --token argument." >&2
    usage
    exit 1
fi

export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq curl openssl python3 tar util-linux

install_dir="$(mktemp -d)"
trap 'rm -rf -- "${{install_dir}}"' EXIT

cat > "${{install_dir}}/cert-node-agent.sh" <<'EOF_SSL_SYNC_NODE_AGENT'
{agent_script.rstrip()}
EOF_SSL_SYNC_NODE_AGENT

cat > "${{install_dir}}/cert-node-pull.sh" <<'EOF_SSL_SYNC_NODE_PULL'
{pull_script.rstrip()}
EOF_SSL_SYNC_NODE_PULL

if [[ -z "${{PUBLIC_KEY_FILE}}" && -n "${{AGENT_PUBLIC_KEY}}" && "${{MASTER_URL}}" == https://* ]]; then
    PUBLIC_KEY_FILE="${{install_dir}}/public.pem"
    printf '%s\n' "${{AGENT_PUBLIC_KEY}}" > "${{PUBLIC_KEY_FILE}}"
fi
if [[ -n "${{PUBLIC_KEY_FILE}}" ]]; then
    key_args=(--install-public-key "${{PUBLIC_KEY_FILE}}")
    [[ "${{ROTATE_PUBKEY}}" == 0 ]] || key_args+=(--rotate-pubkey)
    bash "${{install_dir}}/cert-node-agent.sh" "${{key_args[@]}}"
elif [[ "${{ROTATE_PUBKEY}}" == 1 ]]; then
    echo "[ERROR] --rotate-pubkey requires a trusted node upgrade public key." >&2
    exit 1
elif [[ ! -s /etc/ssl-sync-agent.pub ]]; then
    echo "[WARN] No upgrade signing key is installed. Signed upgrades require a trusted public key." >&2
fi

mkdir -p /usr/local/bin /etc/default /etc/systemd/system /var/log
install -d -m 700 "${{CERT_DIR}}"
install -m 750 "${{install_dir}}/cert-node-agent.sh" /usr/local/bin/cert-node-agent.sh
install -m 750 "${{install_dir}}/cert-node-pull.sh" /usr/local/bin/cert-node-pull.sh

cat > /etc/systemd/system/cert-puller.service <<'EOF_SSL_SYNC_NODE_SERVICE'
{service_unit.rstrip()}
EOF_SSL_SYNC_NODE_SERVICE

cat > /etc/systemd/system/cert-puller.timer <<'EOF_SSL_SYNC_NODE_TIMER'
{timer_unit.rstrip()}
EOF_SSL_SYNC_NODE_TIMER

if [[ -f "${{CONFIG_FILE}}" ]]; then
    cp "${{CONFIG_FILE}}" "${{CONFIG_FILE}}.bak.$(date '+%Y%m%d_%H%M%S')"
fi

config_tmp="$(mktemp "${{CONFIG_FILE}}.XXXXXX")"
trap 'rm -rf -- "${{install_dir}}"; rm -f -- "${{config_tmp}}"' EXIT
if [[ "${{PRESERVE_CONFIG}}" == 1 && -f "${{CONFIG_FILE}}" ]]; then
    cat "${{CONFIG_FILE}}" > "${{config_tmp}}"
    if [[ "${{MASTER_URL}}" != "${{OLD_MASTER_URL}}" || "${{TOKEN}}" != "${{OLD_TOKEN}}" ||
          "${{CERT_DIR}}" != "${{OLD_CERT_DIR}}" || "${{ALLOW_INSECURE}}" != "${{OLD_ALLOW_INSECURE}}" ]]; then
        printf '\n# Updated node connection settings\nMASTER_URL=%q\nNODE_TOKEN=%q\nCERT_BASE_DIR=%q\nALLOW_INSECURE=%q\n' \
            "${{MASTER_URL}}" "${{TOKEN}}" "${{CERT_DIR}}" "${{ALLOW_INSECURE}}" >> "${{config_tmp}}"
    fi
    echo "[INFO] Existing node settings preserved: ${{CONFIG_FILE}}"
else
    {{
        printf 'MASTER_URL=%q\nNODE_TOKEN=%q\nCERT_BASE_DIR=%q\nALLOW_INSECURE=%q\n' \
            "${{MASTER_URL}}" "${{TOKEN}}" "${{CERT_DIR}}" "${{ALLOW_INSECURE}}"
        cat <<'EOF_SSL_SYNC_NODE_CONFIG'
TMP_BASE='/tmp/ssl_update'
TG_BOT_TOKEN=''
TG_CHAT_ID=''
SERVICE_TEST_CMD='nginx -t'
SERVICE_RELOAD_CMD='systemctl reload nginx'
LOG_FILE='/var/log/cert-node-pull.log'
NODE_NAME=''
NODE_IP=''
NODE_IP_DETECT_URL='https://api.ipify.org'
DOMAINS=()
WEBDAV_URL=''
WEBDAV_AUTH=''
EOF_SSL_SYNC_NODE_CONFIG
    }} > "${{config_tmp}}"
fi
mv -f -- "${{config_tmp}}" "${{CONFIG_FILE}}"

(umask 027; : >> /var/log/cert-node-pull.log)
/usr/local/bin/cert-node-agent.sh --configure-service
systemctl daemon-reload
systemctl enable --now cert-puller.timer

echo "[INFO] Node agent installed successfully."
echo "[INFO] Config file: ${{CONFIG_FILE}}"
echo "[INFO] Trigger a manual sync with: systemctl start cert-puller.service"
echo "[INFO] Follow logs with: journalctl -u cert-puller -f"
"""


def _shell_quote(value: str) -> str:
    return "'" + value.replace("'", "'\"'\"'") + "'"


def _assigned_domain_for_node(db: Database, node_id: str, domain: str) -> dict[str, Any]:
    row = db.query_one(
        """
        SELECT d.*
        FROM domains d
        JOIN node_assignments a ON a.domain_id = d.id
        WHERE a.node_id = ? AND d.domain = ?
        """,
        (node_id, domain),
    )
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail={"error": "Domain is not assigned to this node"})
    return row


def _add_bytes_to_archive(archive: tarfile.TarFile, name: str, payload: bytes) -> None:
    info = tarfile.TarInfo(name=name)
    info.size = len(payload)
    info.mode = 0o600
    info.mtime = int(time.time())
    archive.addfile(info, io.BytesIO(payload))


async def _notify_node_command_result(
    db: Database,
    event_hub: EventHub,
    command_row: dict[str, Any],
    node: dict[str, Any],
    payload: NodeCommandAck,
) -> None:
    settings_row = db.query_one("SELECT value FROM app_settings WHERE key = 'settings'")
    settings = merged_settings(settings_row["value"] if settings_row else "{}")
    telegram_settings = settings.get("telegram", {})
    bot_token = str(telegram_settings.get("botToken") or "").strip()
    chat_id = str(telegram_settings.get("chatId") or "").strip()
    if not bot_token or not chat_id:
        return

    payload_json = loads_object(command_row.get("payload_json"))
    domain_names = payload_json.get("domainNames") or []
    if isinstance(domain_names, list):
        domain_list = ", ".join(str(item) for item in domain_names if item)
    else:
        domain_list = ""

    if command_row.get("type") == "delete_domains":
        action_label = "节点证书删除"
    elif command_row.get("type") == "rollback":
        action_label = "节点证书回滚"
    elif command_row.get("type") == "upgrade_agent":
        action_label = "节点 Agent 升级"
    else:
        action_label = "节点证书下发"
    success = payload.status != "failed"
    title = f"{'✅' if success else '🚨'} [NODE] {node['name']} {action_label}{'完成' if success else '失败'}"
    body_parts: list[str] = []
    if domain_list:
        body_parts.append(f"域名: {domain_list}")
    if payload.summary:
        body_parts.append(payload.summary)
    elif payload.error:
        body_parts.append(payload.error)
    text = title if not body_parts else f"{title}\n\n" + "\n".join(body_parts)

    try:
        response = await asyncio.to_thread(send_telegram_message, bot_token, chat_id, text)
    except Exception as exc:
        if command_row.get("job_id"):
            append_log(db, command_row["job_id"], f"[WARN] Failed to send Telegram notification from Master: {exc}")
        event_hub.publish(
            "node_notify_failed",
            "warning",
            f"Failed to send Telegram notification for node {node['name']}",
            {"nodeId": node["id"], "commandId": command_row["id"], "error": str(exc)},
        )
        return

    message_id = (
        response.get("result", {}).get("message_id")
        if isinstance(response.get("result"), dict)
        else None
    )
    if command_row.get("job_id"):
        append_log(
            db,
            command_row["job_id"],
            f"[INFO] Master Telegram notification sent successfully. message_id={message_id or '(unknown)'}",
        )
