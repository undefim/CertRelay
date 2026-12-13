#!/usr/bin/env bash
# #45: changed domains share one validation and reload; a bad certificate only fails itself.
set -euo pipefail
cd "$(dirname "$0")/.."

work="$(mktemp -d)"
trap 'rm -rf -- "${work}"' EXIT
domains=(a.example.com b.example.com c.example.com)
for domain in "${domains[@]}"; do
    mkdir -p "${work}/incoming/${domain}"
    openssl req -new -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes \
        -addext "subjectAltName=DNS:${domain},DNS:*.${domain}" -subj "/CN=${domain}" -days 30 \
        -keyout "${work}/incoming/${domain}/${domain}.key" -out "${work}/incoming/${domain}/${domain}.cer" 2>/dev/null
    sha256sum "${work}/incoming/${domain}/${domain}.cer" | awk '{print $1}' > "${work}/incoming/${domain}/${domain}.sha256"
done

# shellcheck disable=SC2329 # Invoked by the child sync script.
curl() {
    local output=/dev/null config file
    config="$(cat)"
    while [[ $# -gt 0 ]]; do
        [[ "$1" == -o ]] && { output="$2"; shift; }
        shift
    done
    file="$(sed -n 's|.*/certs/\([^"]*\)".*|\1|p' <<< "${config}")"
    [[ -f "${TEST_ROOT}/incoming/${file}" ]] || return 97
    cp "${TEST_ROOT}/incoming/${file}" "${output}"
    printf 200
}
export -f curl
export TEST_ROOT="${work}" RELOADS="${work}/reloads"

write_config() {
    {
        printf 'CERT_BASE_DIR=%q\nTMP_BASE=%q\nLOG_FILE=%q\n' "${work}/certs" "${work}/tmp" "${work}/node.log"
        printf 'DOMAINS=(%s)\n' "${domains[*]}"
        printf 'SERVICE_TEST_CMD=%q\n' "$1"
        cat <<'CONFIG'
WEBDAV_URL=https://webdav.example.test/certs
WEBDAV_AUTH=fixture:fixture-password
SERVICE_RELOAD_CMD='printf "%s" "$CERT_SYNC_CHANGED_DOMAINS" >> "$RELOADS"; echo --- >> "$RELOADS"'
TELEGRAM_ENABLED=0
CONFIG
    } > "${work}/node.conf"
}

committed() { cmp -s "${work}/certs/$1/$1.cer" "${work}/incoming/$1/$1.cer"; }

# All three succeed with a single validation and reload.
write_config true
bash cert-node-pull.sh --config "${work}/node.conf" >/dev/null 2>&1
[[ "$(grep -c -- --- "${RELOADS}")" == 1 ]] || { echo "expected one reload" >&2; cat "${RELOADS}" >&2; exit 1; }
for domain in "${domains[@]}"; do
    committed "${domain}"
    grep -qx "${domain}" "${RELOADS}"
done

# b fails validation: the batch is retried one by one and only b is rolled back.
rm -rf -- "${work}/certs" "${RELOADS}"
# shellcheck disable=SC2016 # Expanded later by the command runner.
write_config '! grep -qx b.example.com <<< "$CERT_SYNC_CHANGED_DOMAINS"'
if bash cert-node-pull.sh --config "${work}/node.conf" >/dev/null 2>&1; then
    echo "expected b.example.com to fail" >&2
    exit 1
fi
committed a.example.com
committed c.example.com
if committed b.example.com || [[ -e "${work}/certs/b.example.com/.deploy-pending" ]]; then
    echo "b.example.com should have been rolled back" >&2
    exit 1
fi
[[ "$(grep -c -- --- "${RELOADS}")" == 2 ]] || { echo "expected reloads only for a and c" >&2; exit 1; }
echo "batch reload tests passed"
