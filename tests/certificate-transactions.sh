#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."

work="$(mktemp -d)"
trap 'rm -rf -- "${work}"' EXIT
cert_dir="${work}/with space/example.com"
mkdir -p "${cert_dir}" "${work}/incoming"
for path in "${cert_dir}" "${work}/incoming"; do
    openssl req -new -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes \
        -addext "subjectAltName=DNS:example.com,DNS:*.example.com" -subj /CN=example.com -days 2 -keyout "${path}/example.com.key" \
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

# A command already fetched by the agent must not install a newer, unassigned version.
printf 'd\texample.com\t%s\t\n' "$(cat "$work/original/cert.sha256")" > "$work/old-assignment"
printf '\nSERVICE_TEST_CMD=true\n' >> "$config"
if CERT_ASSIGNMENT_SNAPSHOT="$work/old-assignment" bash cert-node-pull.sh --config "$config"; then exit 1; fi
cmp "$cert_dir/cert.sha256" "$work/original/cert.sha256"
grep -q '版本发生变化' "$work/node.log"

# A successful retry commits all three files and preserves the earlier log.
printf '\nSERVICE_TEST_CMD=true\n' >> "${config}"
bash cert-node-pull.sh --config "${config}"
for file in example.com.cer example.com.key cert.sha256; do
    cmp "${cert_dir}/${file}" "${work}/incoming/${file}"
done
grep -q '服务命令失败' "${work}/node.log"
grep -q '服务重载成功' "${work}/node.log"

# A mismatched private key must invalidate the report even when all SHA files match.
# shellcheck source=/dev/null
source /dev/stdin <<< "$(sed -n '/^build_report_for_domain_ids() {$/,/^}$/p' cert-node-agent.sh)"
export ASSIGNMENTS_TSV="$work/assignments" REPORT_JSON="$work/report.json" NODE_SERVICE_ERROR_FILE="$work/service-error"
export CERT_BASE_DIR="$work/with space" PULL_SCRIPT="$work/pull"
cp cert-node-pull.sh "$PULL_SCRIPT"
chmod 700 "$PULL_SCRIPT"
printf 'd\texample.com\t%s\t\n' "$(cat "$cert_dir/cert.sha256")" > "$ASSIGNMENTS_TSV"
previous="$(cat "$work/original/cert.sha256")"
build_report_for_domain_ids d sync 0
grep -q "$previous" "$REPORT_JSON"
# A failed service check during rollback leaves the active pair untouched.
printf '\nSERVICE_TEST_CMD=false\n' >> "$config"
if CERT_ROLLBACK_SHA="$previous" bash cert-node-pull.sh --config "$config"; then exit 1; fi
cmp "$cert_dir/cert.sha256" "$work/incoming/cert.sha256"
printf '\nSERVICE_TEST_CMD=true\n' >> "$config"
CERT_ROLLBACK_SHA="$previous" bash cert-node-pull.sh --config "$config"
rollback_sha="$previous" build_report_for_domain_ids d sync 0
grep -q '"status": "synced"' "$REPORT_JSON"
CERT_REPAIR_ONLY=1 bash cert-node-pull.sh --config "$config"
for file in example.com.cer example.com.key cert.sha256; do
    cmp "$cert_dir/$file" "$work/original/$file"
done
if CERT_ROLLBACK_SHA="$(printf '%064d' 0)" bash cert-node-pull.sh --config "$config"; then exit 1; fi
cmp "$cert_dir/cert.sha256" "$work/original/cert.sha256"
bash cert-node-pull.sh --config "$config"
cp "$work/original/example.com.key" "$cert_dir/example.com.key"
build_report_for_domain_ids d sync 0
python3 - "$REPORT_JSON" <<'PY'
import json, sys
item = json.load(open(sys.argv[1]))["items"][0]
assert item["status"] == "error" and not item["deployedSha256"]
PY
mkdir "$cert_dir/.deploy-completed.Abc123"
cp "$cert_dir/example.com.key" "$cert_dir/.deploy-completed.Abc123/key"
bash cert-node-pull.sh --config "$config"
cmp "$cert_dir/example.com.key" "$work/incoming/example.com.key"
[[ ! -d "$cert_dir/.deploy-completed.Abc123" ]]
if "$PULL_SCRIPT" --inspect other.example.com "$cert_dir/example.com.cer" "$cert_dir/example.com.key"; then
    echo 'accepted an unrelated SAN' >&2
    exit 1
fi

# OpenSSL 3.4+ can set both validity boundaries directly.
if openssl x509 -help 2>&1 | grep -- '-not_before' >/dev/null; then
    for year in 2000 2090; do
        openssl x509 -in "$cert_dir/example.com.cer" -signkey "$cert_dir/example.com.key" \
            -not_before "${year}0101000000Z" -not_after "${year}0201000000Z" -out "$work/dated.cer"
        if "$PULL_SCRIPT" --inspect example.com "$work/dated.cer" "$cert_dir/example.com.key" 2>"$work/invalid"; then
            echo 'accepted a certificate outside its validity window' >&2
            exit 1
        fi
        grep -q '证书已过期或尚未生效' "$work/invalid"
    done
fi

# Test real SNI handshakes against both the new and the previous leaf on loopback.
export -f build_report_for_domain_ids
python3 - "$work" <<'PY'
import json, os, socket, ssl, subprocess, sys, threading
from pathlib import Path

for folder, expected in [("incoming", True), ("original", False)]:
    root = Path(sys.argv[1]) / folder
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(root / "example.com.cer", root / "example.com.key")
    seen = []
    ctx.set_servername_callback(lambda sock, host, context: seen.append(host))
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        server.listen()
        server.settimeout(5)
        def serve():
            for _ in range(1 if expected else 3):
                with server.accept()[0] as conn, ctx.wrap_socket(conn, server_side=True):
                    pass
        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        subprocess.run(["bash", "-c", "build_report_for_domain_ids d sync 0"], check=True,
                       env={**os.environ, "TLS_PROBE_PORT": str(server.getsockname()[1])}, timeout=12)
        thread.join(timeout=6)
        item = json.load(open(os.environ["REPORT_JSON"]))["items"][0]
        assert seen and set(seen) == {"example.com"}
        assert item["tlsVerified"] is expected and item["deployedSha256"], item
        assert item["status"] == ("synced" if expected else "error"), item
PY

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
