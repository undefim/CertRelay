#!/usr/bin/env bash
################################################################################
# cert-master-sync.sh
# SSL 证书自动分发系统 - Master 端核心脚本（多域名版）
# 功能: 循环处理每个域名: 申请 → 校验 → SHA256 → 上传至 WebDAV → TG 通知
#
# 部署路径: /usr/local/bin/cert-master-sync.sh
# 配置加载: /etc/default/acme-master
# 权限:     chmod 750 /usr/local/bin/cert-master-sync.sh
################################################################################

set -Eeuo pipefail
IFS=$'\n\t'

# ── CLI 参数 ──────────────────────────────────────────────────────────────────
CONFIG_FILE="${SSL_SYNC_CONFIG_FILE:-/etc/default/acme-master}"
REQUESTED_DOMAIN=""
DNS_TEST_ONLY=0
TELEGRAM_ENABLED="${TELEGRAM_ENABLED:-1}"
CLI_FORCE_REISSUE=0

while [[ $# -gt 0 ]]; do
    case "$1" in
        --config)
            CONFIG_FILE="$2"
            shift 2
            ;;
        --domain)
            REQUESTED_DOMAIN="$2"
            shift 2
            ;;
        --dns-test)
            DNS_TEST_ONLY=1
            TELEGRAM_ENABLED=0
            shift
            ;;
        --no-telegram)
            TELEGRAM_ENABLED=0
            shift
            ;;
        --force-reissue)
            CLI_FORCE_REISSUE=1
            shift
            ;;
        *)
            echo "[FATAL] 未知参数: $1" >&2
            exit 1
            ;;
    esac
done

# ── 0. 加载配置 ───────────────────────────────────────────────────────────────
if [[ ! -f "${CONFIG_FILE}" ]]; then
    echo "[FATAL] 配置文件不存在: ${CONFIG_FILE}" >&2
    exit 1
fi
# shellcheck source=/dev/null
source "${CONFIG_FILE}"

if [[ ${CLI_FORCE_REISSUE} -eq 1 ]]; then
    FORCE_REISSUE="1"
fi

# 检查必要变量（CF 凭证二选一，不强制 :?）
: "${ACME_HOME:=/root/.acme.sh}" \
  "${BUNDLED_ACME_HOME:=/opt/acme.sh}" \
  "${STAGING_BASE:=/tmp/acme_staging}" \
  "${LOG_FILE:=/var/log/cert-master-sync.log}" \
  "${ACME_SERVER:=letsencrypt}" \
  "${ACME_ACCOUNT_EMAIL:=}"

if [[ "${DNS_TEST_ONLY}" != "1" ]]; then
    : "${WEBDAV_URL:?}" "${WEBDAV_AUTH:?}"
fi

if [[ "${TELEGRAM_ENABLED}" == "1" ]]; then
    : "${TG_BOT_TOKEN:?}" "${TG_CHAT_ID:?}"
fi

# 确保全局默认 DNS 插件已配置
if [[ -z "${DNS_PROVIDER:-}" ]]; then
    echo "[FATAL] 未配置全局默认 DNS 插件: 请在配置文件设置 DNS_PROVIDER (例如 dns_cf)" >&2
    exit 1
fi

# 检查 DOMAINS 数组
if [[ ${#DOMAINS[@]} -eq 0 ]]; then
    # 尝试自动从 DOMAIN_DNS_PROVIDER 关联数组中提取域名（键名）
    if declare -p DOMAIN_DNS_PROVIDER >/dev/null 2>&1; then
        if [[ ${#DOMAIN_DNS_PROVIDER[@]} -gt 0 ]]; then
            DOMAINS=("${!DOMAIN_DNS_PROVIDER[@]}")
        fi
    fi
fi

if [[ ${#DOMAINS[@]} -eq 0 ]]; then
    echo "[FATAL] 域名列表为空: 请在 DOMAINS 数组或 DOMAIN_DNS_PROVIDER 中至少填写一个域名" >&2
    exit 1
fi

if [[ -n "${REQUESTED_DOMAIN}" ]]; then
    DOMAINS=("${REQUESTED_DOMAIN}")
fi

BULK_TG_MODE=0
if [[ ${#DOMAINS[@]} -gt 1 ]]; then
    BULK_TG_MODE=1
fi

# ── 1. 日志函数 ───────────────────────────────────────────────────────────────
curl_secret_option() {
    local option="$1" value="$2"
    [[ "${value}" != *$'\r'* && "${value}" != *$'\n'* ]] || return 1
    value="${value//\\/\\\\}"
    value="${value//\"/\\\"}"
    printf '%s = "%s"\n' "${option}" "${value}"
}

log() {
    local level="$1"; shift
    local msg="$*"
    local ts
    ts="$(date '+%Y-%m-%d %H:%M:%S')"
    echo "[${ts}] [${level}] ${msg}" | tee -a "${LOG_FILE}"
}

# ── 2. Telegram 通知函数 ──────────────────────────────────────────────────────
# HTML 实体转义（防止日志中的 <>& 导致 TG HTTP 400）
html_escape() {
    local s="$1"
    s="${s//&/&amp;}"
    s="${s//</&lt;}"  
    s="${s//>/&gt;}"
    printf '%s' "${s}"
}

# 用法: send_tg_msg "❤️ 标题" "正文"
send_tg_msg() {
    if [[ "${TELEGRAM_ENABLED}" != "1" ]]; then
        log "INFO" "TG 已禁用，跳过通知: $1"
        return 0
    fi

    local title="$1"
    local body="${2:-}"

    # 自动获取公网 IP
    if [[ -z "${MASTER_PUBLIC_IP:-}" ]]; then
        MASTER_PUBLIC_IP="$(curl -q --connect-timeout 2 -s -4 --max-time 2 ifconfig.me 2>/dev/null || echo '未知IP')"
    fi
    local ip_info="[角色: Master] [IP: ${MASTER_PUBLIC_IP}]"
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
    # 全部参数均用 --data-urlencode，避免混用 -d/-–data-urlencode 导致编码不一致引发 HTTP 400
    http_code=$(curl_secret_option url "https://api.telegram.org/bot${TG_BOT_TOKEN}/sendMessage" |
        curl -q --config - --connect-timeout 10 --max-time 15 -s -o /dev/null -w "%{http_code}" \
        --data-urlencode "chat_id=${TG_CHAT_ID}" \
        --data-urlencode "parse_mode=HTML" \
        --data-urlencode "text=${text}" 2>/dev/null) || true

    if [[ "${http_code}" == "200" ]]; then
        log "INFO" "TG 通知已发送: ${title}"
    else
        log "WARN" "TG 通知发送失败, HTTP ${http_code:-err}"
    fi
}

notify_domain_tg() {
    local title="$1"
    local body="${2:-}"
    if [[ "${BULK_TG_MODE}" == "1" ]]; then
        log "INFO" "批量模式已启用，跳过单域名 TG 通知: ${title}"
        return 0
    fi
    send_tg_msg "${title}" "${body}"
}

# ── 3. 上传至 OpenList (WebDAV) ───────────────────────────────────────────────
# 用法: push_to_openlist <local_file> <remote_subpath>
# remote_subpath 示例: "example.com/privkey.pem"
push_to_openlist() {
    local local_file="$1"
    local remote_subpath="$2"
    local remote_url="${WEBDAV_URL}/${remote_subpath}"

    if [[ ! -f "${local_file}" ]]; then
        log "ERROR" "待上传文件不存在: ${local_file}"
        return 1
    fi

    log "INFO" "上传 → ${remote_subpath}"

    local http_code
    http_code=$( { curl_secret_option user "${WEBDAV_AUTH}" && curl_secret_option url "${remote_url}"; } |
        curl -q --config - --connect-timeout 10 --max-time 60 -sS -o /dev/null -w "%{http_code}" \
            --retry 3 --retry-max-time 120 --retry-delay 5 --retry-connrefused -T "${local_file}") || return 1

    case "${http_code}" in
        200|201|204)
            log "INFO" "✅ 上传成功: ${remote_subpath} (HTTP ${http_code})"
            return 0
            ;;
        401|403)
            log "ERROR" "❌ WebDAV 鉴权失败 (HTTP ${http_code}): ${remote_subpath}"
            return 1
            ;;
        *)
            log "ERROR" "❌ 上传失败 (HTTP ${http_code}): ${remote_subpath}"
            return 1
            ;;
    esac
}

# ── 4. 确保 WebDAV 目录存在（MKCOL）──────────────────────────────────────────
ensure_webdav_dir() {
    local dir_path="$1"
    local remote_url="${WEBDAV_URL}/${dir_path}/"
    # WebDAV MKCOL 创建目录，忽略 405(已存在)
    local http_code
    http_code=$( { curl_secret_option user "${WEBDAV_AUTH}" && curl_secret_option url "${remote_url}"; } |
        curl -q --config - --connect-timeout 10 --max-time 15 -sS -o /dev/null -w "%{http_code}" \
            -X MKCOL) || return 1
    log "INFO" "MKCOL ${dir_path} → HTTP ${http_code}"
    [[ "${http_code}" == "201" || "${http_code}" == "405" ]]
}

bootstrap_acme_home() {
    local acme_bin="${ACME_HOME}/acme.sh"
    if [[ -x "${acme_bin}" ]]; then
        return 0
    fi

    local bundled_bin="${BUNDLED_ACME_HOME}/acme.sh"
    if [[ ! -x "${bundled_bin}" ]]; then
        return 1
    fi

    log "WARN" "ACME_HOME 缺少 acme.sh，尝试从镜像内置目录补全: ${BUNDLED_ACME_HOME} -> ${ACME_HOME}"
    install -d -m 700 "${ACME_HOME}"
    cp -a -n "${BUNDLED_ACME_HOME}/." "${ACME_HOME}/"
    chmod 755 "${ACME_HOME}/acme.sh" 2>/dev/null || true
    [[ -x "${ACME_HOME}/acme.sh" ]]
}

# ── 5. 环境预检（全局执行一次）────────────────────────────────────────────────
pre_check() {
    log "INFO" "======== 开始证书同步任务（共 ${#DOMAINS[@]} 个域名）========"

    local acme_bin="${ACME_HOME}/acme.sh"
    if [[ ! -x "${acme_bin}" ]]; then
        bootstrap_acme_home || true
    fi
    if [[ ! -x "${acme_bin}" ]]; then
        log "ERROR" "acme.sh 未找到: ${acme_bin}"
        send_tg_msg "🚨 [FATAL] Master 任务失败" "acme.sh 未安装或路径错误: ${acme_bin}"
        exit 1
    fi

    if [[ "${ACME_SERVER}" == "zerossl" && -z "${ACME_ACCOUNT_EMAIL}" ]]; then
        log "ERROR" "ZeroSSL 需要先配置账户邮箱，请在设置中填写 ACME 账户邮箱，或将默认 CA 改为 letsencrypt"
        send_tg_msg "🚨 [FATAL] Master 任务失败" "ZeroSSL 需要 ACME 账户邮箱，当前 accountEmail 为空"
        exit 1
    fi

    log "INFO" "acme.sh: $("${acme_bin}" --version 2>&1 | head -1)"
    log "INFO" "OpenSSL: $(openssl version)"
    log "INFO" "ACME CA: ${ACME_SERVER}"

    if ! "${acme_bin}" --set-default-ca --server "${ACME_SERVER}" >> "${LOG_FILE}" 2>&1; then
        log "WARN" "设置默认 CA 失败，后续申请仍将显式指定 --server ${ACME_SERVER}"
    fi

    if [[ -n "${ACME_ACCOUNT_EMAIL}" ]]; then
        if ! "${acme_bin}" --register-account -m "${ACME_ACCOUNT_EMAIL}" --server "${ACME_SERVER}" >> "${LOG_FILE}" 2>&1; then
            log "WARN" "注册/刷新 ACME 账户失败，将继续尝试签发: ${ACME_ACCOUNT_EMAIL}"
        fi
    fi

    command -v curl &>/dev/null || { log "ERROR" "curl 未安装"; exit 1; }
    install -d -m 700 "${STAGING_BASE}"
}

# ── 6. 设置 DNS 凭证函数 ──────────────────────────────────────────────────────
setup_dns_credentials() {
    local plugin="$1"
    case "${plugin}" in
        dns_cf)
            [[ -n "${CF_Token:-}"  ]] && export CF_Token
            [[ -n "${CF_Key:-}"   ]] && export CF_Key
            [[ -n "${CF_Email:-}" ]] && export CF_Email
            ;;
        dns_ali)
            [[ -n "${Ali_Key:-}"    ]] && export Ali_Key
            [[ -n "${Ali_Secret:-}" ]] && export Ali_Secret
            ;;
        dns_tencent)
            [[ -n "${Tencent_SecretId:-}"  ]] && export Tencent_SecretId
            [[ -n "${Tencent_SecretKey:-}" ]] && export Tencent_SecretKey
            ;;
        dns_dp)
            [[ -n "${DP_Id:-}"  ]] && export DP_Id
            [[ -n "${DP_Key:-}" ]] && export DP_Key
            ;;
        dns_huaweicloud)
            [[ -n "${HUAWEICLOUD_USERNAME:-}"    ]] && export HUAWEICLOUD_USERNAME
            [[ -n "${HUAWEICLOUD_PASSWORD:-}"    ]] && export HUAWEICLOUD_PASSWORD
            [[ -n "${HUAWEICLOUD_DOMAIN_NAME:-}" ]] && export HUAWEICLOUD_DOMAIN_NAME
            ;;
        dns_gd)
            [[ -n "${GD_Key:-}"    ]] && export GD_Key
            [[ -n "${GD_Secret:-}" ]] && export GD_Secret
            ;;
        *)
            log "WARN" "未知 DNS 插件 ${plugin}，假定环境变量已在配置中 export"
            ;;
    esac
}

# ── 7. 处理单个域名（申请 → 提取 → 上传）────────────────────────────────────
process_domain() (
    local domain="$1"
    local is_new=0
    local staging_dir
    staging_dir="$(mktemp -d "${STAGING_BASE}/${domain}.XXXXXX")" || return 1
    trap 'shred -u -- "${staging_dir}/privkey.pem" 2>/dev/null || true; rm -rf -- "${staging_dir}"' EXIT
    trap 'exit 143' TERM
    trap 'exit 130' INT

    log "INFO" "---- 处理域名: *.${domain} ----"

    # 6a-pre. 本地证书有效期预检（剩余 > 7 天则跳过，避免频繁调用 Let's Encrypt）
    local renew_days="${RENEW_DAYS_BEFORE:-7}"
    # 按 acme.sh 的 ECC 和 RSA 目录名称精确查找。
    local acme_cert=""
    local _f
    for _f in \
        "${ACME_HOME}/*.${domain}_ecc/fullchain.cer" \
        "${ACME_HOME}/${domain}_ecc/fullchain.cer" \
        "${ACME_HOME}/*.${domain}/fullchain.cer" \
        "${ACME_HOME}/${domain}/fullchain.cer"; do
        [[ -f "${_f}" ]] && { acme_cert="${_f}"; break; }
    done
    if [[ "${DNS_TEST_ONLY}" != "1" && -z "${FORCE_REISSUE:-}" && -n "${acme_cert}" ]]; then
        local expire_epoch now_epoch days_left
        expire_epoch=$(openssl x509 -noout -enddate -in "${acme_cert}" 2>/dev/null \
            | cut -d= -f2 | xargs -I{} date -d '{}' '+%s' 2>/dev/null || echo 0)
        now_epoch=$(date '+%s')
        days_left=$(( (expire_epoch - now_epoch) / 86400 ))
        if (( days_left > renew_days )); then
            log "INFO" "[${domain}] 证书剩余 ${days_left} 天 > ${renew_days} 天，跳过申请"
            return 2  # 2 = 跳过（未调用 LE，无需通知）
        fi
        log "INFO" "[${domain}] 证书剩余 ${days_left} 天 ≤ ${renew_days} 天，触发续签"
    else
        log "INFO" "[${domain}] 本地无证书缓存，首次申请"
        is_new=1
    fi

    # 查找当前域名的 DNS 插件（优先 DOMAIN_DNS_PROVIDER，回退 DNS_PROVIDER）
    local dns_plugin="${DNS_PROVIDER}"
    if declare -p DOMAIN_DNS_PROVIDER >/dev/null 2>&1; then
        if [[ -n "${DOMAIN_DNS_PROVIDER[${domain}]:-}" ]]; then
            dns_plugin="${DOMAIN_DNS_PROVIDER[${domain}]}"
        fi
    fi
    log "INFO" "[${domain}] 采用 DNS 插件: ${dns_plugin}"
    setup_dns_credentials "${dns_plugin}"

    local acme_bin="${ACME_HOME}/acme.sh"
    local acme_log="${staging_dir}/acme_issue.log"
    local acme_stage_flag=""
    if [[ "${DNS_TEST_ONLY}" == "1" ]]; then
        acme_stage_flag="--staging"
    fi

    "${acme_bin}" \
        --issue \
        ${acme_stage_flag:+${acme_stage_flag}} \
        ${FORCE_REISSUE:+--force} \
        --server "${ACME_SERVER}" \
        --dns "${dns_plugin}" \
        -d "*.${domain}" \
        -d "${domain}" \
        --home "${ACME_HOME}" \
        --log "${acme_log}" \
        --log-level 2 \
        2>&1 | tee -a "${LOG_FILE}" || {
        local exit_code=$?
        if [[ ${exit_code} -eq 2 ]]; then
            log "INFO" "[${domain}] 证书未到期，跳过申请 (acme.sh exit 2)"
            # 仍继续提取+上传，确保 OpenList 有最新文件
        else
            log "ERROR" "[${domain}] acme.sh 申请失败 (exit ${exit_code})"
            local err_summary
            err_summary="$(tail -20 "${acme_log}" 2>/dev/null || echo '无法读取日志')"
            notify_domain_tg "🚨 [ERROR] 证书申请失败: ${domain}" \
                "退出码: ${exit_code}"$'\n'"日志摘要:"$'\n'"${err_summary}"
            return 1
        fi
    }

    if [[ "${DNS_TEST_ONLY}" == "1" ]]; then
        log "INFO" "[${domain}] ✅ DNS API 实测通过（acme.sh staging）"
        return 0
    fi

    # 6b. 提取证书
    local key_file="${staging_dir}/privkey.pem"
    local chain_file="${staging_dir}/fullchain.pem"

    local acme_dir name suffix
    for suffix in _ecc ""; do
        for name in "*.${domain}" "${domain}"; do
            acme_dir="${ACME_HOME}/${name}${suffix}"
            if [[ -s "${acme_dir}/${name}.key" && -s "${acme_dir}/fullchain.cer" ]]; then
                install -m 600 "${acme_dir}/${name}.key" "${key_file}" &&
                    install -m 644 "${acme_dir}/fullchain.cer" "${chain_file}" || return 1
                break 2
            fi
        done
    done

    if [[ ! -s "${key_file}" ]] || [[ ! -s "${chain_file}" ]]; then
        log "ERROR" "[${domain}] 证书文件提取失败或为空"
        notify_domain_tg "🚨 [ERROR] 证书提取失败: ${domain}" "key 或 fullchain 文件为空"
        return 1
    fi

    # 6c. 私钥与证书一致性校验（兼容 RSA 和 ECC/ECDSA）
    # 注意: openssl pkey 不加 -noout，否则 -noout 会抑制 -pubout 的输出
    local key_pub cert_pub
    key_pub="$(openssl pkey -pubout -in "${key_file}"    2>/dev/null | sha256sum | awk '{print $1}')" || return 1
    cert_pub="$(openssl x509 -pubkey -noout -in "${chain_file}" 2>/dev/null | sha256sum | awk '{print $1}')" || return 1
    if [[ -z "${key_pub}" ]] || [[ "${key_pub}" != "${cert_pub}" ]]; then
        log "ERROR" "[${domain}] 私钥与证书公钥不匹配，禁止上传 (key=${key_pub:0:12}... cert=${cert_pub:0:12}...)"
        notify_domain_tg "🚨 [ERROR] 证书一致性校验失败: ${domain}" "私钥与证书公钥不匹配，已中止上传"
        return 1
    fi
    log "INFO" "[${domain}] ✅ 私钥与证书一致性校验通过"

    local cert_expiry
    cert_expiry="$(openssl x509 -noout -enddate -in "${chain_file}" | cut -d= -f2)" || return 1

    # 6d. 计算 SHA256（对 fullchain.pem 计算）
    local sha256_file="${staging_dir}/cert.sha256"
    local cert_sha256
    cert_sha256="$(sha256sum "${chain_file}" | awk '{print $1}')" || return 1
    printf '%s\n' "${cert_sha256}" > "${sha256_file}" || return 1
    log "INFO" "[${domain}] SHA256: ${cert_sha256}"

    # 6e. 确保 WebDAV 子目录存在，再上传（sha256 最后，防竞态）
    if ! ensure_webdav_dir "${domain}" ||
        ! push_to_openlist "${chain_file}" "${domain}/${domain}.cer" ||
        ! push_to_openlist "${key_file}" "${domain}/${domain}.key" ||
        ! push_to_openlist "${sha256_file}" "${domain}/${domain}.sha256"; then
        log "ERROR" "[${domain}] 文件上传失败"
        notify_domain_tg "🚨 [ERROR] 上传失败: ${domain}" "WebDAV: ${domain}/"
        return 1
    fi

    # 7g. 成功通知
    local notify_title="✅ [SUCCESS] 证书同步: ${domain}"
    if [[ ${is_new} -eq 1 ]]; then
        notify_title="🆕 [NEW] 首次申请成功: ${domain}"
    else
        notify_title="🔄 [RENEW] 证书续签成功: ${domain}"
    fi

    notify_domain_tg "${notify_title}" \
        "到期: ${cert_expiry}
DNS渠道: ${dns_plugin}
SHA256: ${cert_sha256}
上传: ${domain}/
时间: $(date '+%Y-%m-%d %H:%M:%S %Z')"

    log "INFO" "[${domain}] ---- 处理完成 ----"
    if [[ ${is_new} -eq 1 ]]; then
        return 3
    else
        return 0
    fi
)

# ── 主流程 ────────────────────────────────────────────────────────────────────
main() {
    (umask 027; : >> "${LOG_FILE}")
    pre_check
    install -d -m 700 "${STAGING_BASE}"

    local updated_domains=()
    local new_domains=()
    local skipped_domains=()
    local failed_domains=()

    for domain in "${DOMAINS[@]}"; do
        local rc=0
        process_domain "${domain}" || rc=$?
        case ${rc} in
            0) updated_domains+=("${domain}") ;;
            2) skipped_domains+=("${domain}")  ;;
            3) new_domains+=("${domain}")      ;;
            *) failed_domains+=("${domain}")   ;;
        esac
    done

    log "INFO" "======== 任务结束: 新发 ${#new_domains[@]} 续签 ${#updated_domains[@]} 跳过 ${#skipped_domains[@]} 失败 ${#failed_domains[@]} ========"

    # 仅在有更新或失败时发 TG，全部跳过则静默退出
    if [[ ${#updated_domains[@]} -gt 0 || ${#new_domains[@]} -gt 0 || ${#failed_domains[@]} -gt 0 ]]; then
        local summary="新发: ${#new_domains[@]} | 续签: ${#updated_domains[@]} | 跳过: ${#skipped_domains[@]} | 失败: ${#failed_domains[@]}"
        [[ ${#new_domains[@]} -gt 0 ]] && \
            summary+=$'\n\n'"🆕 新申请:"$'\n'"$(printf '  • %s\n' "${new_domains[@]}")"
        [[ ${#updated_domains[@]} -gt 0 ]] && \
            summary+=$'\n\n'"🔄 已续签:"$'\n'"$(printf '  • %s\n' "${updated_domains[@]}")"
        [[ ${#failed_domains[@]} -gt 0 ]] && \
            summary+=$'\n\n'"❌ 失败:"$'\n'"$(printf '  • %s\n' "${failed_domains[@]}")"
        local icon="✅"; [[ ${#failed_domains[@]} -gt 0 ]] && icon="⚠️"
        send_tg_msg "${icon} [SUMMARY] 证书同步汇总" "${summary}"
    else
        log "INFO" "所有域名证书均在有效期内，无需续签，不发送 TG 通知"
    fi

    # 若有失败域名，以非零退出让 systemd 记录错误
    [[ ${#failed_domains[@]} -eq 0 ]] || exit 1
}

on_unexpected_error() {
    local status="$1" line="$2"
    trap - ERR
    if (( BASH_SUBSHELL == 0 )); then
        log "ERROR" "脚本意外退出 (line ${line}, exit ${status})" >&2 || true
        send_tg_msg "🚨 [FATAL] [Master] cert-master-sync 意外退出" "行号: ${line}" >&2 || true
    fi
    exit "${status}"
}
trap 'on_unexpected_error "$?" "$LINENO"' ERR

main "$@"
