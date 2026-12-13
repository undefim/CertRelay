#!/usr/bin/env bash
################################################################################
# cert-node-agent.sh
# API-aware wrapper for cert-node-pull.sh
# 功能:
#   - API 模式: 心跳 -> 拉取分配/命令 -> 调用 puller -> 回报状态 -> ACK 命令
#   - 兼容模式: 未配置 MASTER_URL / NODE_TOKEN 时，退回旧版 puller 直连 WebDAV
################################################################################

set -euo pipefail
IFS=$'\n\t'

export PATH="/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin${PATH:+:${PATH}}"

CONFIG_FILE="/etc/default/cert-node"
PULL_SCRIPT="/usr/local/bin/cert-node-pull.sh"
TMP_ROOT="/tmp/ssl-node-agent"
NODE_API_BASE_SUFFIX="/api/node/v1"
AGENT_VERSION="2026.12.13.1"
PINNED_SIGNING_KEY="/etc/ssl-sync-agent.pub"
CONFIGURE_SERVICE=0
UPGRADE_PUBLIC_KEY=""
ROTATE_PUBKEY=0

usage() {
    cat >&2 <<'EOF'
Usage: cert-node-agent.sh [--config /etc/default/cert-node] [--pull-script /usr/local/bin/cert-node-pull.sh] [--configure-service | --install-public-key PATH [--rotate-pubkey]]
EOF
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --config)
            CONFIG_FILE="${2:?missing config path}"
            shift 2
            ;;
        --pull-script)
            PULL_SCRIPT="${2:?missing pull-script path}"
            shift 2
            ;;
        --install-public-key)
            UPGRADE_PUBLIC_KEY="${2:?missing public-key path}"
            shift 2
            ;;
        --rotate-pubkey)
            ROTATE_PUBKEY=1
            shift
            ;;
        --configure-service)
            CONFIGURE_SERVICE=1
            shift
            ;;
        -h|--help)
            usage
            exit 0
            ;;
        *)
            echo "[FATAL] 未知参数: $1" >&2
            usage
            exit 1
            ;;
    esac
done

if [[ -n "${UPGRADE_PUBLIC_KEY}" ]]; then
    if [[ "${EUID}" != 0 ]]; then
        echo "[ERROR] Install the node upgrade key as root." >&2
        exit 1
    fi
    key_tmp="$(mktemp "${PINNED_SIGNING_KEY}.XXXXXX")"
    trap 'rm -f -- "${key_tmp}"' EXIT
    openssl pkey -pubin -in "${UPGRADE_PUBLIC_KEY}" -pubout -out "${key_tmp}"
    if [[ -e "${PINNED_SIGNING_KEY}" || -L "${PINNED_SIGNING_KEY}" ]]; then
        if openssl pkey -pubin -in "${PINNED_SIGNING_KEY}" -pubout 2>/dev/null | cmp -s - "${key_tmp}"; then
            exit 0
        fi
        if [[ "${ROTATE_PUBKEY}" != 1 ]]; then
            echo "[ERROR] The node already trusts a different upgrade key. Verify the new key, then pass --rotate-pubkey." >&2
            exit 1
        fi
    fi
    mv -f -- "${key_tmp}" "${PINNED_SIGNING_KEY}"
    exit
fi
if [[ "${ROTATE_PUBKEY}" == 1 ]]; then
    echo "[ERROR] --rotate-pubkey requires --install-public-key." >&2
    exit 1
fi

if [[ ! -f "${CONFIG_FILE}" ]]; then
    echo "[FATAL] 配置文件不存在: ${CONFIG_FILE}" >&2
    exit 1
fi
if [[ ! -x "${PULL_SCRIPT}" ]]; then
    echo "[FATAL] puller 脚本不存在或不可执行: ${PULL_SCRIPT}" >&2
    exit 1
fi

# shellcheck source=/dev/null
source "${CONFIG_FILE}"
if ! declare -p DOMAINS >/dev/null 2>&1; then
    DOMAINS=()
fi

MASTER_URL="${MASTER_URL:-}"
NODE_TOKEN="${NODE_TOKEN:-}"
TG_BOT_TOKEN="${TG_BOT_TOKEN:-}"
TG_CHAT_ID="${TG_CHAT_ID:-}"
CERT_BASE_DIR="${CERT_BASE_DIR:-/etc/ssl/certs/acme}"
TMP_BASE="${TMP_BASE:-/tmp/ssl_update}"
LOG_FILE="${LOG_FILE:-/var/log/cert-node-pull.log}"
SERVICE_TEST_CMD="${SERVICE_TEST_CMD:-nginx -t}"
SERVICE_RELOAD_CMD="${SERVICE_RELOAD_CMD:-systemctl reload nginx}"
NODE_NAME="${NODE_NAME:-$(hostname -s)}"
NODE_IP="${NODE_IP:-}"
NODE_IP_DETECT_URL="${NODE_IP_DETECT_URL:-https://api.ipify.org}"

configure_service_paths() {
    local log_dir drop_in_dir path
    log_dir="$(dirname "${LOG_FILE}")"
    drop_in_dir="/etc/systemd/system/cert-puller.service.d"
    for path in "${CERT_BASE_DIR}" "${TMP_BASE}" "${log_dir}"; do
        if [[ "${path}" != /* || "${path}" == / || "${path}" == *$'\n'* || "${path}" == *$'\r'* ]]; then
            printf 'Invalid cert-puller path: %s\n' "${path}" >&2
            return 1
        fi
    done
    install -d -m 700 "${CERT_BASE_DIR}" "${TMP_BASE}" /var/backups/cert-node-agent
    mkdir -p "${log_dir}" "${drop_in_dir}"
    {
        printf '[Service]\n'
        for path in "${CERT_BASE_DIR}" "${TMP_BASE}" "${log_dir}"; do
            [[ "${path}" == /tmp || "${path}" == /tmp/* ]] && continue
            path="${path//\\/\\\\}"
            path="${path//\"/\\\"}"
            path="${path//%/%%}"
            printf 'ReadWritePaths="%s"\n' "${path}"
        done
    } > "${drop_in_dir}/10-config-paths.conf"
    chmod 644 "${drop_in_dir}/10-config-paths.conf"
}

if [[ "${CONFIGURE_SERVICE}" == 1 ]]; then
    configure_service_paths
    exit
fi

mkdir -p "$(dirname "${LOG_FILE}")"

curl_secret_option() {
    local option="$1" value="$2"
    [[ "${value}" != *$'\r'* && "${value}" != *$'\n'* ]] || return 1
    value="${value//\\/\\\\}"
    value="${value//\"/\\\"}"
    printf '%s = "%s"\n' "${option}" "${value}"
}

log() {
    local level="$1"; shift
    local ts
    ts="$(date '+%Y-%m-%d %H:%M:%S')"
    echo "[${ts}] [${level}] [${NODE_NAME}] [agent] $*" | tee -a "${LOG_FILE}" >&2
}

shell_quote() {
    local value="$1"
    value="${value//\'/\'\"\'\"\'}"
    printf "'%s'" "${value}"
}

if [[ "${CERT_SYNC_SYSTEMD:-0}" == 1 && -f /run/cert-puller/timed-out ]]; then
    log "WARN" "上次运行超过 systemd 超时限制，已提交的证书将保留。"
    rm -f /run/cert-puller/timed-out
fi

if [[ -z "${NODE_TOKEN}" ]]; then
    log "INFO" "未配置节点令牌，使用传统独立拉取配置"
    exec "${PULL_SCRIPT}" --config "${CONFIG_FILE}"
fi
if [[ -z "${MASTER_URL}" ]]; then
    log "ERROR" "已配置节点令牌，请同时设置 MASTER_URL"
    exit 1
fi

case "${MASTER_URL}" in
    https://?*) ;;
    http://?*) [[ "${ALLOW_INSECURE:-0}" == 1 ]] || { log "ERROR" "Master URL 必须使用 HTTPS"; exit 1; } ;;
    *) log "ERROR" "Master URL 无效"; exit 1 ;;
esac

MASTER_URL="${MASTER_URL%/}"
NODE_API_BASE="${MASTER_URL}${NODE_API_BASE_SUFFIX}"
STATE_DIR="$(mktemp -d "${TMP_ROOT}.XXXXXX")"
ASSIGNMENTS_JSON="${STATE_DIR}/assignments.json"
ASSIGNMENTS_TSV="${STATE_DIR}/assignments.tsv"
COMMANDS_JSON="${STATE_DIR}/commands.json"
REPORT_JSON="${STATE_DIR}/report.json"
RUNTIME_CONFIG="${STATE_DIR}/cert-node-runtime.conf"
NODE_SERVICE_ERROR_FILE="${STATE_DIR}/service-error"

cleanup() {
    rm -rf "${STATE_DIR}"
}
trap cleanup EXIT

curl_node_api() {
    local method="$1"
    local path="$2"
    local body="${3:-}"
    local output_file="${4:?missing output file}"
    local http_code transport_status=0
    local args=(-X "${method}")
    if [[ -n "${body}" ]]; then
        args+=(-H "Content-Type: application/json" --data "${body}")
    fi
    http_code="$(curl_secret_option header "Authorization: Bearer ${NODE_TOKEN}" |
        curl -q --config - --connect-timeout 10 --max-time 30 -sS -o "${output_file}" -w "%{http_code}" \
            "${args[@]}" "${NODE_API_BASE}${path}")" || transport_status=$?

    if [[ ${transport_status} -ne 0 || "${http_code}" != 2[0-9][0-9] ]]; then
        local detail=""
        if [[ -s "${output_file}" ]]; then
            detail="$(tr '\n' ' ' < "${output_file}")"
        fi
        log "ERROR" "Node API ${method} ${path} 失败 (HTTP ${http_code}) ${detail}"
        return 1
    fi
}

node_heartbeat() {
    local body reported_ip has_upgrade_key=0
    reported_ip="$(detect_node_ip)"
    [[ ! -s "${PINNED_SIGNING_KEY}" ]] || has_upgrade_key=1
    body="$(python3 - "${AGENT_VERSION}" "${CERT_BASE_DIR}" "${reported_ip}" "${has_upgrade_key}" <<'PY'
import json, socket, sys
print(json.dumps({
    "hostname": socket.gethostname(),
    "ip": sys.argv[3],
    "version": sys.argv[1],
    "certDir": sys.argv[2],
    "hasUpgradeKey": sys.argv[4] == "1",
}, ensure_ascii=False))
PY
)"
    curl_node_api "POST" "/heartbeat" "${body}" "${STATE_DIR}/heartbeat.json"
}

detect_node_ip() {
    local candidate="${NODE_IP}"
    if [[ -z "${candidate}" && -n "${NODE_IP_DETECT_URL}" ]]; then
        candidate="$(curl -q --connect-timeout 4 -fsS -4 --max-time 4 "${NODE_IP_DETECT_URL}" 2>/dev/null || true)"
    fi
    python3 - "${candidate}" <<'PY'
import ipaddress, sys
candidate = sys.argv[1].strip()
try:
    print(ipaddress.ip_address(candidate))
except ValueError:
    print("")
PY
}

load_assignments() {
    curl_node_api "GET" "/assignments" "" "${ASSIGNMENTS_JSON}"
    python3 - "${ASSIGNMENTS_JSON}" "${ASSIGNMENTS_TSV}" <<'PY'
import json, sys
source = json.load(open(sys.argv[1], encoding="utf-8"))
with open(sys.argv[2], "w", encoding="utf-8") as fh:
    for item in source.get("assignments", []):
        fields = [
            item.get("domainId") or "",
            item.get("domainName") or "",
            item.get("desiredSha256") or "",
            item.get("expiresAt") or "",
            "hold" if item.get("rollbackSha256") else "active",
        ]
        fh.write("\t".join(fields) + "\n")
PY
    DOMAINS=()
    declare -gA ROLLBACK_HELD=()
    declare -gA DOMAIN_IDS=()
    declare -gA DOMAIN_NAMES_BY_ID=()
    ALL_DOMAIN_IDS_CSV=""
    while IFS=$'\t' read -r domain_id domain_name _rest; do
        [[ -n "${domain_name}" ]] || continue
        if [[ "$_rest" == *hold ]]; then ROLLBACK_HELD["$domain_name"]=1; fi
        DOMAINS+=("${domain_name}")
        DOMAIN_IDS["${domain_name}"]="${domain_id}"
        DOMAIN_NAMES_BY_ID["${domain_id}"]="${domain_name}"
        if [[ -n "${ALL_DOMAIN_IDS_CSV}" ]]; then
            ALL_DOMAIN_IDS_CSV+=","
        fi
        ALL_DOMAIN_IDS_CSV+="${domain_id}"
    done < "${ASSIGNMENTS_TSV}"
}

load_commands() {
    curl_node_api "GET" "/commands" "" "${COMMANDS_JSON}"
    mapfile -t COMMAND_ROWS < <(python3 - "${COMMANDS_JSON}" <<'PY'
import json, sys
data = json.load(open(sys.argv[1], encoding="utf-8"))
for item in data.get("commands", []):
    payload = item.get("payload") or {}
    domain_ids = payload.get("domainIds") or []
    removed_names = payload.get("domainNames") or [] if payload.get("removedDomain") is True else []
    print("\t".join([
        item.get("id") or "",
        item.get("type") or "",
        ",".join(domain_ids) or "-",
        str(payload.get("rollbackSha256") if item.get("type") == "rollback" else payload.get("targetVersion") or "-"),
        ",".join(removed_names) or "-",
    ]))
PY
)
}

resolve_domain_names_from_ids() {
    local domain_ids_csv="$1"
    local result=()
    if [[ -z "${domain_ids_csv}" ]]; then
        return 0
    fi

    local domain_id
    IFS=',' read -r -a _domain_ids <<< "${domain_ids_csv}"
    for domain_id in "${_domain_ids[@]}"; do
        [[ -n "${domain_id}" ]] || continue
        if [[ -n "${DOMAIN_NAMES_BY_ID[${domain_id}]:-}" ]]; then
            result+=("${DOMAIN_NAMES_BY_ID[${domain_id}]}")
        fi
    done

    if (( ${#result[@]} )); then
        printf '%s\n' "${result[@]}"
    fi
}

write_runtime_config_for_domains() {
    local domains=("$@")
    {
        printf "DOMAINS=("
        local domain
        for domain in "${domains[@]}"; do
            printf "%s " "$(shell_quote "${domain}")"
        done
        printf ")\n"
        printf "MASTER_URL=%s\n" "$(shell_quote "${MASTER_URL}")"
        printf "ALLOW_INSECURE=%s\n" "$(shell_quote "${ALLOW_INSECURE:-0}")"
        printf "NODE_TOKEN=%s\n" "$(shell_quote "${NODE_TOKEN}")"
        printf "CERT_BASE_DIR=%s\n" "$(shell_quote "${CERT_BASE_DIR}")"
        printf "TMP_BASE=%s\n" "$(shell_quote "${TMP_BASE}")"
        printf "TELEGRAM_ENABLED='0'\n"
        printf "TG_BOT_TOKEN=%s\n" "$(shell_quote "${TG_BOT_TOKEN}")"
        printf "TG_CHAT_ID=%s\n" "$(shell_quote "${TG_CHAT_ID}")"
        printf "NODE_SERVICE_ERROR_FILE=%s\n" "$(shell_quote "${NODE_SERVICE_ERROR_FILE}")"
        printf "SERVICE_COMMANDS_IN_SANDBOX=%s\n" "$(shell_quote "${SERVICE_COMMANDS_IN_SANDBOX:-0}")"
        printf "SERVICE_TEST_CMD=%s\n" "$(shell_quote "${SERVICE_TEST_CMD}")"
        printf "SERVICE_RELOAD_CMD=%s\n" "$(shell_quote "${SERVICE_RELOAD_CMD}")"
        printf "LOG_FILE=%s\n" "$(shell_quote "${LOG_FILE}")"
        printf "NODE_NAME=%s\n" "$(shell_quote "${NODE_NAME}")"
    } > "${RUNTIME_CONFIG}"
    chmod 600 "${RUNTIME_CONFIG}"
}

# 输出 modern（≥236，可用 --wait/--pipe/--collect）或 legacy（更旧的 systemd，改用轮询）。
# 返回 1 表示服务命令应留在节点服务的沙箱内执行。
transient_service_mode() {
    [[ "${CERT_SYNC_SYSTEMD:-0}" == 1 && "${SERVICE_COMMANDS_IN_SANDBOX:-0}" != 1 ]] || return 1
    local version
    version="$(systemctl --version 2>/dev/null)" || version=""
    if [[ "$version" =~ ^systemd[[:space:]]+([0-9]+) ]]; then
        if (( BASH_REMATCH[1] >= 236 )); then echo modern; else echo legacy; fi
        return 0
    fi
    log "WARN" "无法识别 systemd 版本，将在沙箱内执行服务命令，写入可能受限"
    return 1
}

# 旧版 systemd 没有 --wait/--pipe/--collect：启动临时单元，轮询结束状态，从日志读取输出。
run_transient_legacy() {
    local cmd="$1" unit state code waited=0
    unit="cert-sync-cmd-$$-${RANDOM}"
    LEGACY_OUTPUT=""
    if ! systemd-run --quiet --unit="${unit}" --property=RemainAfterExit=yes \
        --setenv="PATH=${PATH}" --setenv="CERT_SYNC_CHANGED_DOMAINS=${CERT_SYNC_CHANGED_DOMAINS:-}" \
        /bin/bash -c "${cmd//\$/\$\$}" </dev/null >/dev/null 2>&1; then
        LEGACY_OUTPUT="systemd-run 无法启动临时服务"
        return 125
    fi
    while :; do
        state="$(systemctl show -p SubState "${unit}" 2>/dev/null)" || state=""
        state="${state#SubState=}"
        [[ "${state}" == exited || "${state}" == failed ]] && break
        if (( waited >= 240 )); then
            systemctl kill "${unit}" >/dev/null 2>&1 || true
            LEGACY_OUTPUT="服务命令执行超过 2 分钟，已终止"
            systemctl stop "${unit}" >/dev/null 2>&1 || true
            systemctl reset-failed "${unit}" >/dev/null 2>&1 || true
            return 124
        fi
        waited=$((waited + 1))
        sleep 0.5
    done
    code="$(systemctl show -p ExecMainStatus "${unit}" 2>/dev/null)" || code=""
    code="${code#ExecMainStatus=}"
    [[ "${code}" =~ ^[0-9]+$ ]] || code=1
    LEGACY_OUTPUT="$(journalctl -q -u "${unit}" -o cat --no-pager 2>/dev/null)" || LEGACY_OUTPUT=""
    systemctl stop "${unit}" >/dev/null 2>&1 || true
    systemctl reset-failed "${unit}" >/dev/null 2>&1 || true
    return "${code}"
}

run_logged_cmd() {
    local label="$1"
    local cmd="$2"
    local output
    local status=0

    local mode
    mode="$(transient_service_mode)" || mode=""
    if [[ "${mode}" == legacy ]]; then
        run_transient_legacy "${cmd}" || status=$?
        output="${LEGACY_OUTPUT}"
    elif [[ "${mode}" == modern ]]; then
        output="$(systemd-run --quiet --wait --pipe --collect \
            --property=PartOf=cert-puller.service --property=RuntimeMaxSec=2min --property=TimeoutStopSec=5s \
            --setenv="PATH=${PATH}" --setenv="CERT_SYNC_CHANGED_DOMAINS=${CERT_SYNC_CHANGED_DOMAINS:-}" \
            /bin/bash -c "${cmd//\$/\$\$}" </dev/null 2>&1)" || status=$?
    else
        output="$(eval "${cmd}" 2>&1)" || status=$?
    fi
    if [[ -n "${output}" ]]; then
        while IFS= read -r line; do
            log "INFO" "[${label}] ${line}"
        done <<< "${output}"
    fi
    if [[ ${status} -ne 0 ]]; then
        local message="${label}失败 (exit ${status})"
        if [[ "${output}" == *"Read-only file system"* || "${output}" == *"EROFS"* ]]; then
            message="${label}无法写入只读文件系统，请检查服务的日志、PID 路径和 systemd 写入权限。"
        fi
        log "ERROR" "${message}"
        if [[ -n "${NODE_SERVICE_ERROR_FILE:-}" ]]; then
            printf '%s\n' "${message}" > "${NODE_SERVICE_ERROR_FILE}" || true
        fi
    fi
    return "${status}"
}

restore_deleted_certificates() {
    local cert_dir="$1" pending item
    pending="${cert_dir}/.delete-pending"
    [[ -d "${pending}" ]] || return 0
    for item in "${pending}/"*; do
        [[ -e "${item}" || -L "${item}" ]] || continue
        mv -f -- "${item}" "${cert_dir}/" || return 1
    done
    rmdir -- "${pending}"
}

delete_certificates_for_domains() (
    local domains=("$@")
    local changed=()
    local domain cert_dir pending file
    local reload_succeeded=0
    trap '
        if [[ ${reload_succeeded} == 0 ]]; then
            for cert_dir in "${changed[@]}"; do
                restore_deleted_certificates "${cert_dir}" || log "ERROR" "删除回滚失败: ${cert_dir}"
            done
        fi
    ' EXIT
    trap 'exit 143' TERM
    trap 'exit 130' INT
    install -d -m 700 "${CERT_BASE_DIR}" || return 1
    local lock_fd
    exec {lock_fd}>"${CERT_BASE_DIR}/.cert-sync.lock" || return 1
    flock -n "${lock_fd}" || { log "ERROR" "其他证书操作正在运行"; return 1; }

    for domain in "${domains[@]}"; do
        # Deleted domains are no longer in the assignments list.
        if [[ ${#domain} -gt 253 || ! "${domain}" =~ ^([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+([a-z]{2,63}|xn--[a-z0-9-]{1,58}[a-z0-9])$ ]]; then
            log "ERROR" "无效的证书域名"
            return 1
        fi
        cert_dir="${CERT_BASE_DIR}/${domain}"
        if [[ -L "${cert_dir}" ]]; then
            log "ERROR" "证书目录不能是符号链接: ${cert_dir}"
            return 1
        fi
        pending="${cert_dir}/.delete-pending"
        restore_deleted_certificates "${cert_dir}" || return 1
        for file in "${cert_dir}/${domain}.key" "${cert_dir}/${domain}.cer" "${cert_dir}/cert.sha256"; do
            [[ -e "${file}" || -L "${file}" ]] || continue
            if [[ ! -d "${pending}" ]]; then
                mkdir -m 700 -- "${pending}" || return 1
                changed+=("${cert_dir}")
            fi
            mv -- "${file}" "${pending}/" || return 1
        done
    done
    [[ ${#changed[@]} -gt 0 ]] || return 0

    if ! run_logged_cmd "服务校验" "${SERVICE_TEST_CMD}" ||
        ! run_logged_cmd "服务重载" "${SERVICE_RELOAD_CMD}"; then
        log "ERROR" "删除证书后服务命令失败，正在恢复证书"
        return 1
    fi

    reload_succeeded=1
    for cert_dir in "${changed[@]}"; do
        rm -rf -- "${cert_dir}/.delete-pending" || return 1
        find "${cert_dir}" -maxdepth 1 -type f \( -name 'privkey.pem.bak.*' -o -name 'fullchain.pem.bak.*' \) -delete || return 1
        rmdir -- "${cert_dir}" 2>/dev/null || true
        log "INFO" "已删除节点本地证书: ${cert_dir##*/}"
    done
)

build_report_for_domain_ids() {
    local domain_ids_csv="$1"
    local mode="$2"
    local command_exit_code="$3"
    python3 - "${ASSIGNMENTS_TSV}" "${CERT_BASE_DIR}" "${domain_ids_csv}" "${mode}" "${command_exit_code}" "${NODE_SERVICE_ERROR_FILE}" \
        "$PULL_SCRIPT" "${TLS_PROBE_IP:-127.0.0.1}" "${TLS_PROBE_PORT:-}" "${rollback_sha:-}" > "${REPORT_JSON}" <<'PY'
import hashlib
import json
import subprocess
import sys
from pathlib import Path

assignments_path = Path(sys.argv[1])
cert_base_dir = Path(sys.argv[2])
selected_ids = {item for item in sys.argv[3].split(",") if item}
mode = sys.argv[4]
command_exit_code = int(sys.argv[5])

service_error_file = Path(sys.argv[6])
service_error = service_error_file.read_text(encoding="utf-8").strip() if service_error_file.is_file() else ""
pull_script, probe_ip, probe_port = sys.argv[7:10]


def probe(domain, chain):
    # Pin the exact leaf already checked on disk. This does not check public CA trust.
    import ipaddress
    import socket
    import ssl
    import time

    try:
        address = str(ipaddress.ip_address(probe_ip))
        port = int(probe_port)
        if not 1 <= port <= 65535:
            raise ValueError
        expected = ssl.PEM_cert_to_DER_cert(chain.read_text().split("-----END CERTIFICATE-----", 1)[0] + "-----END CERTIFICATE-----")
    except (OSError, ValueError):
        return "TLS 探测配置或证书无效"
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    for attempt in range(3):
        if attempt:
            time.sleep(0.5)
        try:
            with socket.create_connection((address, port), timeout=2) as sock:
                with context.wrap_socket(sock, server_hostname=domain) as tls:
                    if tls.getpeercert(binary_form=True) == expected:
                        return None
                    error = "TLS 服务返回的证书与本地证书不一致"
        except OSError:
            error = "TLS 连接或握手失败"
    return error


def inspect_local(directory, domain):
    chain = directory / f"{domain}.cer"
    key = directory / f"{domain}.key"
    try:
        digest = (directory / "cert.sha256").read_text(encoding="ascii").strip()
        if hashlib.sha256(chain.read_bytes()).hexdigest() != digest:
            return None, None, "本地证书摘要不一致"
        result = subprocess.run(
            [pull_script, "--inspect", domain, chain, key],
            capture_output=True, text=True, timeout=10, stdin=subprocess.DEVNULL,
        )
        if result.returncode or not result.stdout.strip():
            return None, None, result.stderr.strip()[:200] or "本地证书校验失败"
        return digest, result.stdout.strip(), None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None, None, "本地证书或摘要缺失、损坏或无法读取"


def available_backups(directory, domain, current):
    digests = []
    for chain in sorted(directory.glob("fullchain.pem.bak.*"), reverse=True):
        key = directory / ("privkey.pem.bak." + chain.name.split(".bak.", 1)[1])
        if chain.is_symlink() or key.is_symlink() or not chain.is_file() or not key.is_file():
            continue
        try:
            digest = hashlib.sha256(chain.read_bytes()).hexdigest()
            if digest == current or digest in digests:
                continue
            check = subprocess.run([pull_script, "--inspect", domain, chain, key], timeout=10,
                                   stdin=subprocess.DEVNULL, capture_output=True)
            if not check.returncode:
                digests.append(digest)
                if len(digests) == 3:
                    break
        except (OSError, subprocess.SubprocessError):
            continue
    return digests


items = []
for raw_line in assignments_path.read_text(encoding="utf-8").splitlines():
    if not raw_line.strip():
        continue
    domain_id, domain_name, desired_sha, _expires_at = (raw_line.split("\t") + ["", "", "", ""])[:4]
    if selected_ids and domain_id not in selected_ids:
        continue
    if sys.argv[10]:
        desired_sha = sys.argv[10]
    cert_dir = cert_base_dir / domain_name
    journal = cert_dir / ".deploy-pending"
    if journal.is_dir():
        cert_dir = journal / "old"
    deployed_sha, local_expiry, validation_error = inspect_local(cert_dir, domain_name)
    tls_verified = None
    if mode == "delete":
        if deployed_sha:
            status = "synced"
        else:
            status = "pending"
        last_error = None
    else:
        if deployed_sha and (not desired_sha or deployed_sha == desired_sha):
            status = "synced"
            last_error = None
        elif deployed_sha:
            status = "error" if command_exit_code != 0 else "pending"
            last_error = "Desired certificate SHA is not deployed on this node yet."
        else:
            status = "error"
            last_error = validation_error
        if status == "synced" and probe_port:
            last_error = probe(domain_name, cert_dir / f"{domain_name}.cer")
            tls_verified = last_error is None
            if last_error:
                status = "error"

    if service_error and (mode == "delete" or status == "error"):
        status = "error"
        last_error = service_error

    items.append(
        {
            "domainId": domain_id,
            "domainName": domain_name,
            "deployedSha256": deployed_sha,
            "tlsVerified": tls_verified,
            "backupSha256": available_backups(cert_dir, domain_name, deployed_sha) if mode != "delete" else [],
            "status": status,
            "expiresAt": local_expiry,
            "lastError": last_error,
        }
    )

print(json.dumps({"items": items}, ensure_ascii=False))
PY
}

submit_report() {
    curl_node_api "POST" "/reports" "$(cat "${REPORT_JSON}")" "${STATE_DIR}/report-response.json"
}

ack_command_single() {
    local command_id="$1"
    local ack_status="$2"
    local ack_error="$3"
    local ack_summary="${4:-}"
    local payload
    payload="$(python3 - "${ack_status}" "${ack_error}" "${ack_summary}" <<'PY'
import json
import sys
print(json.dumps({"status": sys.argv[1], "error": sys.argv[2] or None, "summary": sys.argv[3] or None}, ensure_ascii=False))
PY
)"
    curl_node_api "POST" "/commands/${command_id}/ack" "${payload}" "${STATE_DIR}/ack-${command_id}.json"
}

build_ack_summary() {
    local mode="$1"
    local command_exit_code="$2"
    python3 - "${REPORT_JSON}" "${NODE_NAME}" "${mode}" "${command_exit_code}" <<'PY'
import json
import sys

report_path = sys.argv[1]
node_name = sys.argv[2]
mode = sys.argv[3]
command_exit_code = int(sys.argv[4])

data = json.load(open(report_path, encoding="utf-8"))
items = data.get("items", [])

def item_name(item: dict[str, object]) -> str:
    return str(item.get("domainName") or item.get("domainId") or "unknown")

if mode == "delete":
    names = [item_name(item) for item in items]
    error_items = [item for item in items if item.get("lastError")]
    status = "failed" if command_exit_code != 0 or error_items else "completed"
    if status == "completed":
        summary = f"节点 {node_name} 已删除 {len(names)} 个域名的本地证书: {', '.join(names)}"
        error = None
    else:
        failed_parts = [
            f"{item_name(item)} ({item.get('lastError') or '删除失败'})"
            for item in error_items
        ] or [", ".join(names)]
        summary = f"节点 {node_name} 删除本地证书失败。\n目标域名: {', '.join(names)}\n失败详情: {'; '.join(failed_parts)}"
        error = str(error_items[0]["lastError"]) if error_items else "Node certificate deletion failed."
else:
    synced = [item_name(item) for item in items if item.get("status") == "synced"]
    pending = [item_name(item) for item in items if item.get("status") == "pending"]
    errors = [item for item in items if item.get("status") == "error"]
    total = len(items)
    status = "failed" if command_exit_code != 0 or errors else "completed"
    lines = [f"节点 {node_name} 证书下发完成：成功 {len(synced)} / {total}。"]
    if synced:
        lines.append(f"已同步: {', '.join(synced)}")
    if pending:
        lines.append(f"待同步: {', '.join(pending)}")
    if errors:
        failed_parts = [
            f"{item_name(item)} ({item.get('lastError') or '同步失败'})"
            for item in errors
        ]
        lines.append(f"失败: {'; '.join(failed_parts)}")
        error = str(errors[0].get("lastError") or "Node synchronization failed.")
    elif command_exit_code != 0:
        lines.append("执行失败，请检查节点日志。")
        error = "Node synchronization failed."
    else:
        error = None
    summary = "\n".join(lines)

print(json.dumps({"status": status, "error": error, "summary": summary}, ensure_ascii=False))
PY
}

process_sync_command() {
    local command_id="$1"
    local domain_ids_csv="$2"
    shift 2
    local domains=("$@")
    local command_exit_code=0

    log "INFO" "执行下发命令 ${command_id}: ${domains[*]}"
    rm -f -- "${NODE_SERVICE_ERROR_FILE}"
    write_runtime_config_for_domains "${domains[@]}" || return 1
    local repair_only=0
    [[ -n "$command_id" ]] || repair_only=1
    CERT_ASSIGNMENT_SNAPSHOT="$ASSIGNMENTS_TSV" CERT_REPAIR_ONLY="$repair_only" CERT_ROLLBACK_SHA="${rollback_sha:-}" \
        "${PULL_SCRIPT}" --config "${RUNTIME_CONFIG}" || command_exit_code=$?
    build_report_for_domain_ids "${domain_ids_csv}" "sync" "${command_exit_code}" || return 1
    submit_report || return 1
    local ack_payload ack_status ack_error ack_summary
    ack_payload="$(build_ack_summary "sync" "${command_exit_code}")"
    ack_status="$(python3 -c 'import json,sys; print(json.loads(sys.stdin.read()).get("status","completed"))' <<< "${ack_payload}")"
    ack_error="$(python3 -c 'import json,sys; print(json.loads(sys.stdin.read()).get("error") or "")' <<< "${ack_payload}")"
    ack_summary="$(python3 -c 'import json,sys; print(json.loads(sys.stdin.read()).get("summary") or "")' <<< "${ack_payload}")"
    if [[ -n "$command_id" ]]; then
        ack_command_single "${command_id}" "${ack_status}" "${ack_error}" "${ack_summary}" || return 1
    fi
    [[ "${ack_status}" == "completed" ]]
}

process_delete_command() {
    local command_id="$1"
    local domain_ids_csv="$2"
    shift 2
    local domains=("$@")
    local command_exit_code=0

    log "INFO" "执行删除命令 ${command_id}: ${domains[*]}"
    rm -f -- "${NODE_SERVICE_ERROR_FILE}"
    delete_certificates_for_domains "${domains[@]}" || command_exit_code=$?
    build_report_for_domain_ids "${domain_ids_csv}" "delete" "${command_exit_code}"
    submit_report
    local ack_payload ack_status ack_error ack_summary
    ack_payload="$(build_ack_summary "delete" "${command_exit_code}")"
    ack_status="$(python3 -c 'import json,sys; print(json.loads(sys.stdin.read()).get("status","completed"))' <<< "${ack_payload}")"
    ack_error="$(python3 -c 'import json,sys; print(json.loads(sys.stdin.read()).get("error") or "")' <<< "${ack_payload}")"
    ack_summary="$(python3 -c 'import json,sys; print(json.loads(sys.stdin.read()).get("summary") or "")' <<< "${ack_payload}")"
    ack_command_single "${command_id}" "${ack_status}" "${ack_error}" "${ack_summary}"
    [[ "${ack_status}" == "completed" ]]
}

process_removed_domain_command() {
    local command_id="$1" names="$2"
    local domain selected=() candidates=()
    IFS=',' read -r -a candidates <<< "${names}"
    for domain in "${candidates[@]}"; do
        # Keep the certificate if this domain has since been assigned again.
        [[ -n "${domain}" && -z "${DOMAIN_IDS[${domain}]:-}" ]] || continue
        selected+=("${domain}")
    done
    rm -f -- "${NODE_SERVICE_ERROR_FILE}"
    if [[ ${#selected[@]} -eq 0 ]]; then
        ack_command_single "${command_id}" completed "" "Certificate kept because the domain is assigned again."
    elif delete_certificates_for_domains "${selected[@]}"; then
        ack_command_single "${command_id}" completed "" "Removed certificates for: ${selected[*]}"
    else
        local error="Node certificate deletion failed. Check the node log."
        [[ ! -s "${NODE_SERVICE_ERROR_FILE}" ]] || error="$(cat "${NODE_SERVICE_ERROR_FILE}")"
        ack_command_single "${command_id}" failed "${error}"
        return 1
    fi
}

process_upgrade_command() {
    local command_id="$1"
    local target_version="$2"
    local upgrade_dir="${STATE_DIR}/agent-upgrade"
    local bundle_file="${upgrade_dir}/agent-bundle.tar.gz"
    local http_code curl_status=0 actual_version

    install -d -m 700 "${upgrade_dir}"
    log "INFO" "开始升级 Node Agent: ${AGENT_VERSION} -> ${target_version:-latest}"
    http_code="$(curl_secret_option header "Authorization: Bearer ${NODE_TOKEN}" |
        curl -q --config - --connect-timeout 10 -sS -o "${bundle_file}" -w "%{http_code}" \
        --max-time 120 --max-filesize 1048576 --retry 3 --retry-max-time 120 --retry-delay 3 --retry-connrefused \
        "${NODE_API_BASE}/agent/bundle")" || curl_status=$?
    if [[ ${curl_status} -ne 0 || "${http_code}" != "200" ]]; then
        local error="Agent upgrade bundle download failed (curl ${curl_status}, HTTP ${http_code:-000})."
        log "ERROR" "${error}"
        ack_command_single "${command_id}" "failed" "${error}"
        return 1
    fi

    if [[ ! -s "${PINNED_SIGNING_KEY}" ]]; then
        local error="No pinned release signing key. Install the trusted public key before upgrading."
        ack_command_single "${command_id}" "failed" "${error}"
        return 1
    fi
    if ! actual_version="$(python3 - "${upgrade_dir}" "${target_version}" "${PINNED_SIGNING_KEY}" "${AGENT_VERSION}" <<'PYTHON_AGENT_VERIFY'
import hashlib
import json
import subprocess
import sys
import tarfile
from pathlib import Path

root, expected_version, public_key, installed_version = Path(sys.argv[1]), *sys.argv[2:]
required = {"cert-node-agent.sh", "cert-node-pull.sh", "cert-puller.service", "cert-puller.timer"}
names = required | {"manifest.json", "manifest.sig"}
with tarfile.open(root / "agent-bundle.tar.gz", "r:gz") as archive:
    contents = {}
    for member in archive:
        if member.name not in names or member.name in contents or not member.isfile() or member.size > 1024 * 1024:
            raise SystemExit("invalid upgrade archive content")
        contents[member.name] = archive.extractfile(member).read()
    if set(contents) != names or len(contents["manifest.sig"]) != 64:
        raise SystemExit("incomplete upgrade bundle")
    for name in ("manifest.json", "manifest.sig"):
        (root / name).write_bytes(contents[name])
    subprocess.run(
        ["openssl", "pkeyutl", "-verify", "-pubin", "-inkey", public_key, "-rawin",
         "-in", str(root / "manifest.json"), "-sigfile", str(root / "manifest.sig")],
        check=True, stdout=subprocess.DEVNULL, timeout=10,
    )
    manifest = json.loads(contents["manifest.json"])
    version = manifest.get("version")
    if not version or version != expected_version:
        raise SystemExit("upgrade version mismatch")
    if tuple(map(int, version.split("."))) <= tuple(map(int, installed_version.split("."))):
        raise SystemExit("upgrade must advance the installed version")
    files = manifest.get("files") or {}
    if set(files) != required:
        raise SystemExit("upgrade manifest file list mismatch")
    for name in required:
        if hashlib.sha256(contents[name]).hexdigest() != files[name]["sha256"]:
            raise SystemExit(f"checksum mismatch: {name}")
    for name in required:
        (root / name).write_bytes(contents[name])
    print(version)
PYTHON_AGENT_VERIFY
)"; then
        local error="Agent upgrade bundle verification failed."
        log "ERROR" "${error}"
        ack_command_single "${command_id}" "failed" "${error}"
        return 1
    fi

    if ! bash -n "${upgrade_dir}/cert-node-agent.sh" || ! bash -n "${upgrade_dir}/cert-node-pull.sh"; then
        local error="Agent upgrade script syntax validation failed."
        log "ERROR" "${error}"
        ack_command_single "${command_id}" "failed" "${error}"
        return 1
    fi

    local backup_dir
    backup_dir="$(mktemp -d /var/backups/cert-node-agent/release.XXXXXX)" || return 1
    install -d -m 700 "${backup_dir}"
    cp -a /usr/local/bin/cert-node-agent.sh /usr/local/bin/cert-node-pull.sh \
        /etc/systemd/system/cert-puller.service /etc/systemd/system/cert-puller.timer \
        "${backup_dir}/" 2>/dev/null || true

    if ! install -m 750 "${upgrade_dir}/cert-node-agent.sh" /usr/local/bin/cert-node-agent.sh.new \
        || ! install -m 750 "${upgrade_dir}/cert-node-pull.sh" /usr/local/bin/cert-node-pull.sh.new \
        || ! install -m 644 "${upgrade_dir}/cert-puller.service" /etc/systemd/system/cert-puller.service.new \
        || ! install -m 644 "${upgrade_dir}/cert-puller.timer" /etc/systemd/system/cert-puller.timer.new; then
        local error="Unable to stage upgraded agent files."
        log "ERROR" "${error}"
        ack_command_single "${command_id}" "failed" "${error}"
        return 1
    fi
    if ! mv -f /usr/local/bin/cert-node-agent.sh.new /usr/local/bin/cert-node-agent.sh \
        || ! mv -f /usr/local/bin/cert-node-pull.sh.new /usr/local/bin/cert-node-pull.sh \
        || ! mv -f /etc/systemd/system/cert-puller.service.new /etc/systemd/system/cert-puller.service \
        || ! mv -f /etc/systemd/system/cert-puller.timer.new /etc/systemd/system/cert-puller.timer; then
        local error="Unable to activate upgraded agent files. Backup: ${backup_dir}"
        log "ERROR" "${error}"
        ack_command_single "${command_id}" "failed" "${error}"
        return 1
    fi

    if ! systemctl daemon-reload || ! systemctl restart cert-puller.timer; then
        local error="Agent files were installed, but systemd reload failed. Check the node manually."
        log "ERROR" "${error}"
        ack_command_single "${command_id}" "failed" "${error}"
        return 1
    fi

    local summary="Node Agent upgraded successfully: ${AGENT_VERSION} -> ${actual_version}. Backup: ${backup_dir}"
    log "INFO" "${summary}"
    ack_command_single "${command_id}" "completed" "" "${summary}"
}

main() {
    log "INFO" "开始 API 模式节点同步"
    node_heartbeat
    load_assignments
    load_commands

    if [[ ${#COMMAND_ROWS[@]} -eq 0 ]]; then
        if [[ ${#DOMAINS[@]} -eq 0 ]]; then
            log "INFO" "当前节点没有分配任何域名"
        else
            log "INFO" "当前没有待执行命令"
            if [[ "${CERT_AUTO_REPAIR:-0}" == 1 ]]; then
                local name ids="" active=()
                for name in "${DOMAINS[@]}"; do
                    [[ -z "${ROLLBACK_HELD[$name]:-}" ]] || continue
                    # A deleted assignment has no commit marker. Never reinstall it on an idle tick.
                    [[ -f "$CERT_BASE_DIR/$name/cert.sha256" || -d "$CERT_BASE_DIR/$name/.deploy-pending" ]] || continue
                    active+=("$name")
                    ids+="${ids:+,}${DOMAIN_IDS[$name]}"
                done
                if (( ${#active[@]} )); then
                    process_sync_command "" "$ids" "${active[@]}"
                fi
            fi
        fi
        return 0
    fi

    local overall_exit_code=0
    local row
    for row in "${COMMAND_ROWS[@]}"; do
        local command_id command_type domain_ids_csv target_version removed_names
        IFS=$'\t' read -r command_id command_type domain_ids_csv target_version removed_names <<< "${row}"
        [[ -n "${command_id}" ]] || continue
        [[ "${domain_ids_csv}" == "-" ]] && domain_ids_csv=""

        if [[ "${command_type}" == "upgrade_agent" ]]; then
            process_upgrade_command "${command_id}" "${target_version}" || overall_exit_code=1
            continue
        fi

        if [[ "${command_type}" == "delete_domains" && -n "${removed_names}" && "${removed_names}" != "-" ]]; then
            process_removed_domain_command "${command_id}" "${removed_names}" || overall_exit_code=1
            continue
        fi

        local selected_domain_ids_csv="${domain_ids_csv}"
        if [[ "${command_type}" == "sync_all" ]]; then
            selected_domain_ids_csv="${ALL_DOMAIN_IDS_CSV}"
        fi

        mapfile -t selected_domains < <(resolve_domain_names_from_ids "${selected_domain_ids_csv}")
        if [[ ${#selected_domains[@]} -eq 0 ]]; then
            ack_command_single "${command_id}" "failed" "No matching assigned domains found on this node."
            overall_exit_code=1
            continue
        fi

        case "${command_type}" in
            rollback)
                if [[ ! "$target_version" =~ ^[a-f0-9]{64}$ || ${#selected_domains[@]} != 1 ]]; then
                    ack_command_single "$command_id" failed "Invalid backup selection"
                    overall_exit_code=1
                    continue
                fi
                rollback_sha="$target_version" process_sync_command "$command_id" "$selected_domain_ids_csv" "${selected_domains[@]}" || overall_exit_code=1
                ;;
            sync_all|sync_domains)
                process_sync_command "${command_id}" "${selected_domain_ids_csv}" "${selected_domains[@]}" || overall_exit_code=1
                ;;
            delete_domains)
                process_delete_command "${command_id}" "${selected_domain_ids_csv}" "${selected_domains[@]}" || overall_exit_code=1
                ;;
            *)
                ack_command_single "${command_id}" "failed" "Unsupported node command type: ${command_type}"
                overall_exit_code=1
                ;;
        esac
    done

    if [[ "${overall_exit_code}" -ne 0 ]]; then
        log "ERROR" "节点命令执行完成，但存在失败项"
    else
        log "INFO" "节点命令执行完成"
    fi
    return "${overall_exit_code}"
}

main "$@"
