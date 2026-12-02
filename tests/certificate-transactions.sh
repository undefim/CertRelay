#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."

work="$(mktemp -d)"
trap 'rm -rf -- "${work}"' EXIT
cert_dir="${work}/with space/example.com"
mkdir -p "${cert_dir}" "${work}/incoming"
for path in "${cert_dir}" "${work}/incoming"; do
    openssl req -new -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes \
        -subj /CN=example.com -days 2 -keyout "${path}/example.com.key" \
        -out "${path}/example.com.cer" 2>/dev/null
    sha256sum "${path}/example.com.cer" | awk '{print $1}' > "${path}/cert.sha256"
done
cp -a "${cert_dir}" "${work}/original"

# Use a curl test double to inspect argv and mock the WebDAV transport.
# shellcheck disable=SC2329 # Invoked by the child sync scripts.
curl() {
    local arg output=/dev/null config
    for arg in "$@"; do
        [[ "${arg}" != *fixture-password* ]] || return 99
    done
    config="$(cat)"
    [[ "${config}" == *'user = "fixture:fixture-password"'* ]] || return 98
    while [[ $# -gt 0 ]]; do
        case "$1" in
            -o) output="$2"; shift ;;
        esac
        shift
    done
    case "${config}" in
        *'/slow.example.com/slow.example.com.sha256"'*) touch "${TEST_ROOT}/slow-started"; sleep 30 ;;
        *'/example.com/example.com.sha256"'*) cp "${TEST_ROOT}/incoming/cert.sha256" "${output}" ;;
        *'/example.com/example.com.cer"'*) cp "${TEST_ROOT}/incoming/example.com.cer" "${output}" ;;
        *'/example.com/example.com.key"'*) cp "${TEST_ROOT}/incoming/example.com.key" "${output}" ;;
        *) return 97 ;;
    esac
    printf 200
}
export -f curl
export TEST_ROOT="${work}"

config="${work}/node.conf"
{
    printf 'CERT_BASE_DIR=%q\nTMP_BASE=%q\nLOG_FILE=%q\nNODE_SERVICE_ERROR_FILE=%q\n' \
        "${work}/with space" "${work}/tmp" "${work}/node.log" "${work}/service-error"
    cat <<'CONFIG'
DOMAINS=(example.com)
WEBDAV_URL=https://webdav.example.test/certs
WEBDAV_AUTH=fixture:fixture-password
SERVICE_TEST_CMD='echo "Read-only file system" >&2; false'
SERVICE_RELOAD_CMD=true
TELEGRAM_ENABLED=0
CONFIG
} > "${config}"

# Failed validation restores the prior chain, key and digest.
if bash cert-node-pull.sh --config "${config}"; then
    echo "expected failed service validation" >&2
    exit 1
fi
for file in example.com.cer example.com.key cert.sha256; do
    cmp "${cert_dir}/${file}" "${work}/original/${file}"
done
[[ ! -e "${cert_dir}/.deploy-pending" ]]
grep -q '只读文件系统' "${work}/service-error"
grep -q '服务命令失败' "${work}/node.log" || exit 1

# A successful retry commits all three files and preserves the earlier log.
printf '\nSERVICE_TEST_CMD=true\n' >> "${config}"
bash cert-node-pull.sh --config "${config}"
for file in example.com.cer example.com.key cert.sha256; do
    cmp "${cert_dir}/${file}" "${work}/incoming/${file}"
done
grep -q '服务命令失败' "${work}/node.log"
grep -q '服务重载成功' "${work}/node.log"

# Retention keeps matching versions even when the certificate directory has spaces.
# shellcheck source=/dev/null
source /dev/stdin <<< "$(sed -n '/^prune_certificate_backups() {$/,/^}$/p' cert-node-pull.sh)"
for version in 1 2 3 4 5; do
    touch "${cert_dir}/privkey.pem.bak.20990101_00000${version}"
    touch "${cert_dir}/fullchain.pem.bak.20990101_00000${version}"
done
prune_certificate_backups "${cert_dir}"
keys=("${cert_dir}/"privkey.pem.bak.*)
chains=("${cert_dir}/"fullchain.pem.bak.*)
[[ ${#keys[@]} == 3 && ${#chains[@]} == 3 ]]
for index in "${!keys[@]}"; do
    [[ "${keys[index]##*.}" == "${chains[index]##*.}" ]]
done

# A failed delete command keeps all installed files and their backups.
# shellcheck source=/dev/null
source /dev/stdin <<< "$(sed -n '/^restore_deleted_certificates() {$/,/^build_report_for_domain_ids() {/p' cert-node-agent.sh | sed '$d')"
log() { printf '%s\n' "$*" >&2; }
run_logged_cmd() { "${2}"; }
export CERT_BASE_DIR="${work}/with space" SERVICE_TEST_CMD=false SERVICE_RELOAD_CMD=true
if delete_certificates_for_domains example.com; then
    echo "expected failed delete" >&2
    exit 1
fi
for file in example.com.cer example.com.key cert.sha256; do
    cmp "${cert_dir}/${file}" "${work}/incoming/${file}"
done
[[ ! -e "${cert_dir}/.delete-pending" ]]
[[ -f "${keys[0]}" && -f "${chains[0]}" ]]

# TERM while fetching the second domain preserves the first completed transaction.
for file in example.com.cer example.com.key cert.sha256; do
    cp "${work}/original/${file}" "${cert_dir}/${file}"
done
printf '\nDOMAINS=(example.com slow.example.com)\n' >> "${config}"
python3 - "${config}" "${work}/slow-started" <<'PYTHON_TIMEOUT'
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

config, marker = sys.argv[1], Path(sys.argv[2])
process = subprocess.Popen(["bash", "cert-node-pull.sh", "--config", config], start_new_session=True)
try:
    deadline = time.monotonic() + 10
    while not marker.exists() and process.poll() is None and time.monotonic() < deadline:
        time.sleep(0.025)
    assert marker.exists(), "The second domain did not start"
    os.killpg(process.pid, signal.SIGTERM)
    assert process.wait(timeout=5) == 143
finally:
    if process.poll() is None:
        os.killpg(process.pid, signal.SIGKILL)
        process.wait()
PYTHON_TIMEOUT
for file in example.com.cer example.com.key cert.sha256; do
    cmp "${cert_dir}/${file}" "${work}/incoming/${file}"
done
[[ ! -e "${cert_dir}/.deploy-pending" ]]

# A failed key upload leaves the published digest untouched and removes staging.
# shellcheck disable=SC2329 # Invoked by the child sync scripts.
curl() {
    local config
    config="$(cat)"
    case "${config}" in
        *'/example.com/"'*) printf 201 ;;
        *'/example.com/example.com.cer"'*) printf 201 ;;
        *'/example.com/example.com.key"'*) printf 500 ;;
        *'/example.com/example.com.sha256"'*) touch "${TEST_ROOT}/digest-uploaded"; printf 201 ;;
        *) return 96 ;;
    esac
}
export -f curl
mkdir -p "${work}/acme/*.example.com_ecc"
cp "${work}/incoming/example.com.key" "${work}/acme/*.example.com_ecc/*.example.com.key"
cp "${work}/incoming/example.com.cer" "${work}/acme/*.example.com_ecc/fullchain.cer"
printf '#!/usr/bin/env bash\nexit 0\n' > "${work}/acme/acme.sh"
chmod 700 "${work}/acme/acme.sh"
{
    printf 'ACME_HOME=%q\nSTAGING_BASE=%q\nLOG_FILE=%q\n' "${work}/acme" "${work}/staging" "${work}/master.log"
    cat <<'CONFIG'
DOMAINS=(example.com)
DNS_PROVIDER=dns_cf
WEBDAV_URL=https://webdav.example.test/certs
WEBDAV_AUTH=fixture:fixture-password
CONFIG
} > "${work}/master.conf"
if bash cert-master-sync.sh --config "${work}/master.conf" --force-reissue --no-telegram; then
    echo "expected failed WebDAV upload" >&2
    exit 1
fi
[[ ! -e "${work}/digest-uploaded" ]]
[[ -z "$(find "${work}/staging" -mindepth 1 -print -quit)" ]]
grep -q '文件上传失败' "${work}/master.log"
