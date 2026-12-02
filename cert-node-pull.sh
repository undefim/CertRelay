#!/usr/bin/env bash
################################################################################
# cert-node-pull.sh
# SSL 证书自动分发系统 - Node 端核心脚本（多域名版）
# 功能: 循环处理每个域名: 拉取 SHA256 → 对比 → 下载 → 双重校验 → 原子更新
#       所有域名处理完成后，统一执行一次服务重载（避免多次抖动）
#
# 部署路径: /usr/local/bin/cert-node-pull.sh
# 配置加载: /etc/default/cert-node
# 权限:     chmod 750 /usr/local/bin/cert-node-pull.sh
################################################################################

set -Eeuo pipefail
IFS=$'\n\t'

# systemd 的默认 PATH 可能缺少 /usr/sbin 或自定义 nginx 路径，导致脚本内
# `nginx -t` 与手动登录 shell 命中的命令不同。
export PATH="/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin${PATH:+:${PATH}}"

# ── 0. 加载配置 ───────────────────────────────────────────────────────────────
CONFIG_FILE="/etc/default/cert-node"
while [[ $# -gt 0 ]]; do
    case "$1" in
        --config)
            CONFIG_FILE="${2:?missing config path}"
            shift 2
            ;;
        *)
            echo "[FATAL] 未知参数: $1" >&2
            exit 1
            ;;
    esac
done

if [[ ! -f "${CONFIG_FILE}" ]]; then
    echo "[FATAL] 配置文件不存在: ${CONFIG_FILE}" >&2
    exit 1
fi
# shellcheck source=/dev/null
source "${CONFIG_FILE}"

if ! declare -p DOMAINS >/dev/null 2>&1; then
    DOMAINS=()
fi

WEBDAV_URL="${WEBDAV_URL:-}"
WEBDAV_AUTH="${WEBDAV_AUTH:-}"
MASTER_URL="${MASTER_URL:-}"
NODE_TOKEN="${NODE_TOKEN:-}"
TELEGRAM_ENABLED="${TELEGRAM_ENABLED:-1}"
TG_BOT_TOKEN="${TG_BOT_TOKEN:-}"
TG_CHAT_ID="${TG_CHAT_ID:-}"
CERT_BASE_DIR="${CERT_BASE_DIR:-/etc/ssl/certs/acme}"
TMP_BASE="${TMP_BASE:-/tmp/ssl_update}"
LOG_FILE="${LOG_FILE:-/var/log/cert-node-pull.log}"
SERVICE_TEST_CMD="${SERVICE_TEST_CMD:-nginx -t}"
SERVICE_RELOAD_CMD="${SERVICE_RELOAD_CMD:-systemctl reload nginx}"
NODE_NAME="${NODE_NAME:-$(hostname -s)}"

if [[ ${#DOMAINS[@]} -eq 0 ]]; then
    echo "[FATAL] DOMAINS 数组为空" >&2
    exit 1
fi

if [[ -n "${NODE_TOKEN}" && -z "${MASTER_URL}" ]]; then
    echo "[FATAL] 已配置节点令牌，请同时设置 MASTER_URL" >&2
    exit 1
fi
if [[ -z "${NODE_TOKEN}" && ( -z "${WEBDAV_URL}" || -z "${WEBDAV_AUTH}" ) ]]; then
    echo "[FATAL] 请配置 Master API，或为传统独立模式配置 WebDAV" >&2
    exit 1
fi

if [[ -n "${MASTER_URL}" && -n "${NODE_TOKEN}" ]]; then
    case "${MASTER_URL}" in
        https://?*) ;;
        http://?*) [[ "${ALLOW_INSECURE:-0}" == 1 ]] || { echo "[FATAL] Master URL 必须使用 HTTPS" >&2; exit 1; } ;;
        *) echo "[FATAL] Master URL 无效" >&2; exit 1 ;;
    esac
fi

MASTER_URL="${MASTER_URL%/}"
MASTER_CERT_API_BASE="${MASTER_URL}/api/node/v1/certificates"

# ── 1. 日志 ───────────────────────────────────────────────────────────────────
curl_secret_option() {
    local option="$1" value="$2"
    [[ "${value}" != *$'\r'* && "${value}" != *$'\n'* ]] || return 1
    value="${value//\\/\\\\}"
    value="${value//\"/\\\"}"
    printf '%s = "%s"\n' "${option}" "${value}"
}

log() {
    local level="$1"; shift
    local ts; ts="$(date '+%Y-%m-%d %H:%M:%S')"
    echo "[${ts}] [${level}] [${NODE_NAME}] $*" >> "${LOG_FILE}"
    echo "[${level}] $*" >&2
}

LAST_CMD_OUTPUT=""

tail_cmd_output() {
    local output="$1"
    if [[ -z "${output}" ]]; then
        printf '无输出'
        return 0
    fi
    printf '%s\n' "${output}" | tail -n 20
}

run_service_cmd() {
    local label="$1"
    local cmd="$2"
    local output status=0

    if [[ "${CERT_SYNC_SYSTEMD:-0}" == 1 && "${SERVICE_COMMANDS_IN_SANDBOX:-0}" != 1 ]]; then
        output="$(systemd-run --quiet --wait --pipe --collect --service-type=exec \
            --property=PartOf=cert-puller.service --property=RuntimeMaxSec=2min --property=TimeoutStopSec=5s \
            --setenv="PATH=${PATH}" --setenv="CERT_SYNC_CHANGED_DOMAINS=${CERT_SYNC_CHANGED_DOMAINS:-}" \
            /bin/bash -c "${cmd}" </dev/null 2>&1)" || status=$?
    else
        output="$(eval "${cmd}" 2>&1)" || status=$?
    fi
    LAST_CMD_OUTPUT="${output}"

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

# ── 2. Telegram 告警 ──────────────────────────────────────────────────────────
html_escape() {
    local s="$1"
    s="${s//&/&amp;}"
    s="${s//</&lt;}"
    s="${s//>/&gt;}"
    printf '%s' "${s}"
}

send_tg_msg() {
    local title="$1"; local body="${2:-}"

    if [[ "${TELEGRAM_ENABLED}" != "1" ]]; then
        log "INFO" "TG 已由 Master 接管，跳过节点直发: ${title}"
        return 0
    fi

    if [[ -z "${TG_BOT_TOKEN}" || -z "${TG_CHAT_ID}" ]]; then
        log "INFO" "TG 未配置，跳过通知: ${title}"
        return 0
    fi

    # 自动获取公网 IP 并追加到 body（带缓存避免频繁请求）
    if [[ -z "${NODE_PUBLIC_IP:-}" ]]; then
        NODE_PUBLIC_IP="$(curl -q --connect-timeout 2 -s -4 --max-time 2 ifconfig.me 2>/dev/null || echo '未知IP')"
    fi
    local ip_info="[角色: Node] [IP: ${NODE_PUBLIC_IP}]"
    if [[ -n "${body}" ]]; then
        body="${body}"$'\n\n'"${ip_info}"
    else
        body="${ip_info}"
    fi

    local safe_title safe_body text
    safe_title="$(html_escape "${title}")"
    safe_body="$(html_escape "${body}")"
    text="$(printf '<b>%s</b>\n<pre>%s</pre>' "${safe_title}" "${safe_body}")"
    local http_code
    # 全部参数用 --data-urlencode，避免混用导致 HTTP 400
    http_code=$(curl_secret_option url "https://api.telegram.org/bot${TG_BOT_TOKEN}/sendMessage" |
        curl -q --config - --connect-timeout 10 --max-time 15 -s -o /dev/null -w "%{http_code}" \
        --data-urlencode "chat_id=${TG_CHAT_ID}" \
        --data-urlencode "parse_mode=HTML" \
        --data-urlencode "text=${text}" 2>/dev/null) || true
    log "INFO" "TG → ${title} (HTTP ${http_code:-err})"
}

# ── 3. 下载单个文件（WebDAV GET）─────────────────────────────────────────────
fetch_file_via_webdav() {
    local remote_subpath="$1"; local local_path="$2"
    local http_code
    http_code=$( { curl_secret_option user "${WEBDAV_AUTH}" && curl_secret_option url "${WEBDAV_URL}/${remote_subpath}"; } |
        curl -q --config - --connect-timeout 10 --max-time 60 -sS -L -o "${local_path}" -w "%{http_code}" \
            --retry 3 --retry-max-time 120 --retry-delay 5 --retry-connrefused) || return 1
    if [[ "${http_code}" == "200" ]]; then
        log "INFO" "✅ 下载成功: ${remote_subpath}"; return 0
    else
        log "ERROR" "❌ 下载失败 (HTTP ${http_code}): ${remote_subpath}"; return 1
    fi
}

fetch_sha_via_master() {
    local domain="$1"; local local_path="$2"
    local http_code
    http_code="$(curl_secret_option header "Authorization: Bearer ${NODE_TOKEN}" |
        curl -q --config - --connect-timeout 10 -sS -o "${local_path}" -w "%{http_code}" \
        --max-time 60 --retry 3 --retry-max-time 120 --retry-delay 5 --retry-connrefused \
        "${MASTER_CERT_API_BASE}/${domain}/sha256")" || return 1
    if [[ "${http_code}" == "200" ]]; then
        log "INFO" "✅ 通过 Master API 获取 SHA256 成功: ${domain}"
        return 0
    fi
    log "ERROR" "❌ 通过 Master API 获取 SHA256 失败 (HTTP ${http_code}): ${domain}"
    return 1
}

fetch_bundle_via_master() {
    local domain="$1"; local tmp_dir="$2"
    local bundle_path="${tmp_dir}/bundle.tar.gz"
    local http_code
    http_code="$(curl_secret_option header "Authorization: Bearer ${NODE_TOKEN}" |
        curl -q --config - --connect-timeout 10 -sS -o "${bundle_path}" -w "%{http_code}" \
        --max-time 120 --max-filesize 1048576 --retry 3 --retry-max-time 120 --retry-delay 5 --retry-connrefused \
        "${MASTER_CERT_API_BASE}/${domain}/bundle")" || return 1
    if [[ "${http_code}" != "200" ]]; then
        log "ERROR" "❌ 通过 Master API 获取证书包失败 (HTTP ${http_code}): ${domain}"
        return 1
    fi
    if ! python3 - "${bundle_path}" "${tmp_dir}" <<'PYTHON_CERT_BUNDLE'
import sys
import tarfile
from pathlib import Path

allowed = {"fullchain.pem", "privkey.pem", "cert.sha256"}
seen = set()
with tarfile.open(sys.argv[1], "r:gz") as archive:
    for member in archive:
        if member.name not in allowed or member.name in seen or not member.isfile() or member.size > 1024 * 1024:
            raise SystemExit("invalid certificate bundle")
        path = Path(sys.argv[2]) / member.name
        with path.open("xb") as stream:
            stream.write(archive.extractfile(member).read())
        seen.add(member.name)
PYTHON_CERT_BUNDLE
    then
        log "ERROR" "❌ Master 证书包解压失败: ${domain}"
        return 1
    fi
    if [[ ! -f "${tmp_dir}/fullchain.pem" || ! -f "${tmp_dir}/privkey.pem" ]]; then
        log "ERROR" "❌ Master 证书包内容不完整: ${domain}"
        return 1
    fi
    log "INFO" "✅ 通过 Master API 获取证书包成功: ${domain}"
    return 0
}

fetch_remote_sha256() {
    local domain="$1"; local local_path="$2"
    if [[ -n "${MASTER_URL}" && -n "${NODE_TOKEN}" ]]; then
        fetch_sha_via_master "${domain}" "${local_path}"
        return $?
    fi
    fetch_file_via_webdav "${domain}/${domain}.sha256" "${local_path}"
}

fetch_cert_files() {
    local domain="$1"; local tmp_dir="$2"
    if [[ -n "${MASTER_URL}" && -n "${NODE_TOKEN}" ]]; then
        fetch_bundle_via_master "${domain}" "${tmp_dir}"
        return $?
    fi
    fetch_file_via_webdav "${domain}/${domain}.cer" "${tmp_dir}/fullchain.pem" &&
        fetch_file_via_webdav "${domain}/${domain}.key" "${tmp_dir}/privkey.pem"
}

# ── 4. 清理单个域名的临时文件 ─────────────────────────────────────────────────
cleanup_tmp() {
    local tmp_dir="$1"
    find "${tmp_dir}" -type f -exec shred -u {} \; 2>/dev/null || \
        rm -f "${tmp_dir}"/*.pem "${tmp_dir}"/*.sha256 2>/dev/null || true
}

prune_certificate_backups() {
    local cert_dir="$1" chain timestamp
    local LC_ALL=C
    local chains=("${cert_dir}"/fullchain.pem.bak.*)
    local kept=0 index
    for ((index=${#chains[@]}-1; index>=0; index--)); do
        chain="${chains[index]}"
        [[ -f "${chain}" ]] || continue
        timestamp="${chain##*.bak.}"
        if [[ -f "${cert_dir}/privkey.pem.bak.${timestamp}" && ${kept} -lt 3 ]]; then
            kept=$((kept + 1))
        else
            rm -f -- "${chain}" "${cert_dir}/privkey.pem.bak.${timestamp}" || return 1
        fi
    done
    local key
    for key in "${cert_dir}"/privkey.pem.bak.*; do
        [[ -f "${key}" ]] || continue
        timestamp="${key##*.bak.}"
        [[ -f "${cert_dir}/fullchain.pem.bak.${timestamp}" ]] || rm -f -- "${key}" || return 1
    done
}

# 暂存与目标文件位于同一文件系统，确保逐文件原子替换。
restore_certificate() {
    local domain="$1" cert_dir transaction file original destination
    cert_dir="${CERT_BASE_DIR}/${domain}"
    transaction="${cert_dir}/.deploy-pending"
    [[ -d "${transaction}" ]] || return 0
    for file in "${domain}.key" "${domain}.cer" cert.sha256; do
        original="${transaction}/old/${file}"
        destination="${cert_dir}/${file}"
        if [[ -e "${original}" || -L "${original}" ]]; then
            # Files that were never replaced still share the original inode.
            if [[ "${original}" -ef "${destination}" && ! -L "${original}" && ! -L "${destination}" ]]; then
                continue
            fi
            rm -f -- "${transaction}/restore" &&
                ln -P -- "${original}" "${transaction}/restore" &&
                mv -f -- "${transaction}/restore" "${destination}" || return 1
        else
            rm -f -- "${destination}" || return 1
        fi
    done
    rm -rf -- "${transaction}"
}

stage_certificate() {
    local domain="$1" tmp_dir="$2" sha="$3" cert_dir="$4"
    local stage file
    stage="$(mktemp -d "${cert_dir}/.deploy.XXXXXX")" || return 1
    if ! (
        mkdir "${stage}/old" || exit 1
        for file in "${domain}.key" "${domain}.cer" cert.sha256; do
            if [[ -e "${cert_dir}/${file}" || -L "${cert_dir}/${file}" ]]; then
                ln -P -- "${cert_dir}/${file}" "${stage}/old/${file}" || exit 1
            fi
        done
        install -m 600 "${tmp_dir}/privkey.pem" "${stage}/${domain}.key" &&
            install -m 644 "${tmp_dir}/fullchain.pem" "${stage}/${domain}.cer" &&
            printf '%s\n' "${sha}" > "${stage}/sha" &&
            install -m 644 "${stage}/sha" "${stage}/cert.sha256"
    ); then
        rm -rf -- "${stage}"
        return 1
    fi
    local transaction="${cert_dir}/.deploy-pending"
    mv -- "${stage}" "${transaction}" || return 1
    if ! (
        for file in "${domain}.key" "${domain}.cer"; do
            mv -f -- "${transaction}/${file}" "${cert_dir}/${file}" || exit 1
        done
    ); then
        restore_certificate "${domain}" || log "ERROR" "[${domain}] 证书恢复失败: ${transaction}"
        return 1
    fi
}

commit_certificate() {
    local domain="$1" cert_dir timestamp
    cert_dir="${CERT_BASE_DIR}/${domain}"
    # Rename the journal first so interruption while pruning cannot undo a reload.
    local committed; committed="$(mktemp -d "${cert_dir}/.deploy-completed.XXXXXX")" || return 1
    mv -- "${cert_dir}/.deploy-pending" "${committed}/backup" || return 1
    mv -f -- "${committed}/backup/cert.sha256" "${cert_dir}/cert.sha256" || return 1
    local old="${committed}/backup/old"
    if [[ -f "${old}/${domain}.key" && -f "${old}/${domain}.cer" ]]; then
        timestamp="$(date '+%Y%m%d_%H%M%S')-${committed##*.}"
        if ! cp -p -- "${old}/${domain}.key" "${cert_dir}/privkey.pem.bak.${timestamp}" ||
            ! cp -p -- "${old}/${domain}.cer" "${cert_dir}/fullchain.pem.bak.${timestamp}"; then
            log "WARN" "[${domain}] 保存证书备份失败: ${committed}"
            return 0
        fi
        prune_certificate_backups "${cert_dir}" || log "WARN" "[${domain}] 清理证书备份失败"
    fi
    rm -rf -- "${committed}"
}

cleanup_run() {
    trap - ERR
    if [[ ${LOCK_ACQUIRED} == 1 && ${RELOAD_SUCCEEDED} == 0 ]]; then
        local domain
        for domain in "${DOMAINS[@]}"; do
            restore_certificate "${domain}" || log "ERROR" "[${domain}] 证书恢复失败"
        done
    fi
    if [[ -n "${RUN_TMP}" ]]; then
        rm -rf -- "${RUN_TMP}" || log "ERROR" "无法清理暂存目录 ${RUN_TMP}"
    fi
}

# ── 5. 处理单个域名 ───────────────────────────────────────────────────────────
# 返回值:
#   0 = 已更新（需要 reload）
#   2 = 无变化（SHA256 一致，跳过）
#   1 = 错误
process_domain() {
    local domain="$1"
    local cert_dir="${CERT_BASE_DIR}/${domain}"
    local tmp_dir="${RUN_TMP}/${domain}"
    local sha256_file="${cert_dir}/cert.sha256"

    restore_certificate "${domain}" || return 1
    install -d -m 700 "${tmp_dir}" || return 1
    log "INFO" "---- 检查域名: *.${domain} ----"

    # 5a. 预检：拉取远程 SHA256
    local remote_sha256_tmp="${tmp_dir}/remote.sha256"
    if ! fetch_remote_sha256 "${domain}" "${remote_sha256_tmp}"; then
        send_tg_msg "🚨 [ERROR] [${NODE_NAME}] 无法获取 SHA256: ${domain}" \
            "请检查 WebDAV 或 Master API 拉取通道可用性"
        cleanup_tmp "${tmp_dir}"
        return 1
    fi
    local remote_sha256; remote_sha256="$(tr -d '[:space:]' < "${remote_sha256_tmp}")"

    # 5b. 对比本地 SHA256（一致则静默跳过）
    if [[ -f "${sha256_file}" && -s "${cert_dir}/${domain}.key" && -s "${cert_dir}/${domain}.cer" ]]; then
        local local_sha256; local_sha256="$(tr -d '[:space:]' < "${sha256_file}")"
        local local_chain_sha
        local_chain_sha="$(sha256sum "${cert_dir}/${domain}.cer" | awk '{print $1}')" || return 1
        if [[ "${remote_sha256}" == "${local_sha256}" && "${remote_sha256}" == "${local_chain_sha}" ]]; then
            log "INFO" "[${domain}] SHA256 一致，无需更新"
            cleanup_tmp "${tmp_dir}"
            return 2  # 特殊返回值：跳过
        fi
        log "INFO" "[${domain}] SHA256 变化，触发更新"
    else
        log "INFO" "[${domain}] 首次部署"
    fi

    # 5c. 下载证书文件
    if ! fetch_cert_files "${domain}" "${tmp_dir}"; then
        send_tg_msg "🚨 [ERROR] [${NODE_NAME}] 证书下载失败: ${domain}" \
            "请检查 WebDAV 或 Master API 拉取通道可用性"
        cleanup_tmp "${tmp_dir}"; return 1
    fi

    # 5d. 完整性校验（SHA256）
    local actual_sha256; actual_sha256="$(sha256sum "${tmp_dir}/fullchain.pem" | awk '{print $1}')"
    if [[ "${actual_sha256}" != "${remote_sha256}" ]]; then
        log "ERROR" "[${domain}] SHA256 校验失败 期望:${remote_sha256} 实际:${actual_sha256}"
        send_tg_msg "🚨 [ERROR] [${NODE_NAME}] SHA256 校验失败: ${domain}" \
            "期望: ${remote_sha256}"$'\n'"实际: ${actual_sha256}"$'\n'"已中止"
        cleanup_tmp "${tmp_dir}"; return 1
    fi
    log "INFO" "[${domain}] ✅ SHA256 完整性校验通过"

    # 5e. 一致性校验（公钥比对，兼容 RSA 和 ECC/ECDSA）
    # 注意: openssl pkey 不加 -noout，否则 -noout 会抑制 -pubout 的输出
    local key_pub cert_pub
    key_pub="$(openssl pkey -pubout -in "${tmp_dir}/privkey.pem" 2>/dev/null | sha256sum | awk '{print $1}')" || key_pub=""
    cert_pub="$(openssl x509 -pubkey -noout -in "${tmp_dir}/fullchain.pem" 2>/dev/null | sha256sum | awk '{print $1}')" || cert_pub=""
    if [[ -z "${key_pub}" ]] || [[ "${key_pub}" != "${cert_pub}" ]]; then
        log "ERROR" "[${domain}] 私钥与证书公钥不匹配 (key=${key_pub:0:12}... cert=${cert_pub:0:12}...)"
        send_tg_msg "🚨 [ERROR] [${NODE_NAME}] 证书不匹配: ${domain}" "私钥与证书公钥不匹配，已中止"
        cleanup_tmp "${tmp_dir}"; return 1
    fi
    log "INFO" "[${domain}] ✅ 私钥与证书一致性校验通过"

    local cert_expiry; cert_expiry="$(openssl x509 -noout -enddate -in "${tmp_dir}/fullchain.pem" | cut -d= -f2)"

    if ! install -d -m 700 "${cert_dir}" ||
        ! stage_certificate "${domain}" "${tmp_dir}" "${remote_sha256}" "${cert_dir}"; then
        log "ERROR" "[${domain}] 证书部署失败"
        return 1
    fi

    cleanup_tmp "${tmp_dir}"

    log "INFO" "[${domain}] 证书文件已暂存，等待服务重载。到期: ${cert_expiry}"

    # 把域名和到期时间传出去（通过全局数组）
    UPDATED_DOMAINS+=("${domain}")
    UPDATED_EXPIRY+=("${cert_expiry}")
    return 0
}

# ── 主流程 ────────────────────────────────────────────────────────────────────
main() {
    (umask 027; : >> "${LOG_FILE}")
    install -d -m 700 "${CERT_BASE_DIR}" "${TMP_BASE}"
    local lock_fd
    exec {lock_fd}>"${CERT_BASE_DIR}/.cert-sync.lock"
    if ! flock -n "${lock_fd}"; then
        log "ERROR" "其他证书操作正在运行"
        return 1
    fi
    LOCK_ACQUIRED=1
    RUN_TMP="$(mktemp -d "${TMP_BASE}/run.XXXXXX")"

    log "INFO" "======== [${NODE_NAME}] 开始证书拉取（共 ${#DOMAINS[@]} 个域名）========"

    # 全局结果跟踪
    UPDATED_DOMAINS=()
    UPDATED_EXPIRY=()
    local failed_domains=()
    local skipped=0

    for domain in "${DOMAINS[@]}"; do
        local rc=0
        process_domain "${domain}" || rc=$?   # || 防止 set -e 在返回非零时提前退出
        case ${rc} in
            0) :;; # 已更新，记录在 UPDATED_DOMAINS
            2) (( skipped++ )) || true;;
            *) failed_domains+=("${domain}");;
        esac
    done

    # 若有更新，统一执行一次服务重载
    if [[ ${#UPDATED_DOMAINS[@]} -gt 0 ]]; then
        local CERT_SYNC_CHANGED_DOMAINS
        printf -v CERT_SYNC_CHANGED_DOMAINS '%s\n' "${UPDATED_DOMAINS[@]}"
        export CERT_SYNC_CHANGED_DOMAINS
        log "INFO" "执行服务校验: ${SERVICE_TEST_CMD}"
        if ! run_service_cmd "服务校验" "${SERVICE_TEST_CMD}"; then
            local test_output
            test_output="$(tail_cmd_output "${LAST_CMD_OUTPUT}")"
            log "ERROR" "❌ 服务配置校验失败，正在恢复更新前的证书"
            send_tg_msg "🚨 [ERROR] [${NODE_NAME}] 服务校验失败" \
                "命令: ${SERVICE_TEST_CMD}"$'\n'"退出输出:"$'\n'"${test_output}"$'\n\n'"回滚域名: $(printf '%s\n' "${UPDATED_DOMAINS[@]}")"$'\n'"请手动检查 Nginx 配置"
            exit 1
        fi

        log "INFO" "执行服务重载: ${SERVICE_RELOAD_CMD}"
        if ! run_service_cmd "服务重载" "${SERVICE_RELOAD_CMD}"; then
            local reload_output
            reload_output="$(tail_cmd_output "${LAST_CMD_OUTPUT}")"
            send_tg_msg "🚨 [ERROR] [${NODE_NAME}] 服务重载失败" \
                "命令: ${SERVICE_RELOAD_CMD}"$'\n'"退出输出:"$'\n'"${reload_output}"
            exit 1
        fi
        RELOAD_SUCCEEDED=1
        log "INFO" "✅ 服务重载成功"
        local i update_list="" committed_count=0
        for i in "${!UPDATED_DOMAINS[@]}"; do
            domain="${UPDATED_DOMAINS[$i]}"
            if commit_certificate "${domain}"; then
                committed_count=$((committed_count + 1))
                update_list+="${domain} → 到期: ${UPDATED_EXPIRY[$i]}"$'\n'
            else
                log "ERROR" "[${domain}] 无法提交同步标记，下次重新部署"
                failed_domains+=("${domain}")
            fi
        done

        local summary="更新: ${committed_count} 个 | 跳过: ${skipped} 个 | 失败: ${#failed_domains[@]} 个"$'\n\n'"${update_list}"
        [[ ${#failed_domains[@]} -gt 0 ]] && summary+="失败: $(printf '%s\n' "${failed_domains[@]}")"
        local icon="✅"; [[ ${#failed_domains[@]} -gt 0 ]] && icon="⚠️"
        send_tg_msg "${icon} [INFO] [${NODE_NAME}] 证书更新汇总" "${summary}"
    else
        log "INFO" "所有域名证书均无变化，无需重载服务"
        if [[ ${#failed_domains[@]} -gt 0 ]]; then
            send_tg_msg "⚠️ [WARN] [${NODE_NAME}] 部分域名拉取失败" \
                "失败: $(printf '%s\n' "${failed_domains[@]}")"
        fi
    fi

    log "INFO" "======== [${NODE_NAME}] 拉取完成 更新:${#UPDATED_DOMAINS[@]} 跳过:${skipped} 失败:${#failed_domains[@]} ========"
    [[ ${#failed_domains[@]} -eq 0 ]] || exit 1
}

on_unexpected_error() {
    local status="$1" line="$2"
    trap - ERR
    if (( BASH_SUBSHELL == 0 )); then
        log "ERROR" "脚本意外退出 (line ${line}, exit ${status})" >&2 || true
        send_tg_msg "🚨 [FATAL] [${NODE_NAME}] cert-node-pull 意外退出" "行号: ${line}" >&2 || true
    fi
    exit "${status}"
}
trap 'on_unexpected_error "$?" "$LINENO"' ERR

RUN_TMP=""
LOCK_ACQUIRED=0
RELOAD_SUCCEEDED=0
trap cleanup_run EXIT
trap 'exit 143' TERM
trap 'exit 130' INT

main "$@"
