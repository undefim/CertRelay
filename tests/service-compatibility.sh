#!/usr/bin/env bash
# #42: pick the right service command runner for the installed systemd version.
set -euo pipefail
cd "$(dirname "$0")/.."
export CERT_SYNC_SYSTEMD=1 SERVICE_COMMANDS_IN_SANDBOX=0
log() { :; }
sleep() { :; }
polls_file="$(mktemp)"
trap 'rm -f -- "$polls_file"' EXIT

# Stubs for systemd-run / systemctl / journalctl on a pre-236 host.
# shellcheck disable=SC2329 # Invoked by the sourced functions.
systemd-run() {
    local arg unit="" env="" cmd=""
    for arg in "$@"; do
        case "$arg" in
            --wait|--pipe|--collect) echo "unsupported option $arg" >&2; return 1 ;;
            --unit=*) unit="${arg#--unit=}" ;;
            --setenv=CERT_SYNC_CHANGED_DOMAINS=*) env="${arg#--setenv=CERT_SYNC_CHANGED_DOMAINS=}" ;;
        esac
        cmd="$arg"
    done
    started_unit="$unit"
    # systemd would turn $$ back into $; mimic that before running.
    unit_output="$(CERT_SYNC_CHANGED_DOMAINS="$env" bash -c "${cmd//\$\$/\$}" 2>&1)" && unit_status=0 || unit_status=$?
    echo 0 > "$polls_file"
}
# shellcheck disable=SC2329
systemctl() {
    case "$1" in
        --version) printf 'systemd %s\n' "$stub_version" ;;
        show)
            if [[ "$3" == SubState ]]; then
                # Runs inside $(...), so keep the poll count in a file.
                polls=$(( $(cat "$polls_file") + 1 )); echo "$polls" > "$polls_file"
                if (( polls < 3 )); then echo SubState=running
                elif (( unit_status == 0 )); then echo SubState=exited
                else echo SubState=failed; fi
            else
                echo "ExecMainStatus=${unit_status}"
            fi ;;
        stop|reset-failed|kill) stopped="$2" ;;
    esac
}
# shellcheck disable=SC2329
journalctl() { printf '%s\n' "$unit_output"; }

for script in cert-node-agent.sh cert-node-pull.sh; do
    # shellcheck source=/dev/null
    source /dev/stdin <<< "$(sed -n '/^transient_service_mode() {$/,/^}$/p; /^run_transient_legacy() {$/,/^}$/p' "$script")"
    stub_version=237; [[ "$(transient_service_mode)" == modern ]]
    stub_version=232; [[ "$(transient_service_mode)" == legacy ]]
    stub_version=219; [[ "$(transient_service_mode)" == legacy ]]
    stub_version=236; [[ "$(transient_service_mode)" == modern ]]
    stub_version=255; [[ "$(transient_service_mode)" == modern ]]
    stub_version=""; if transient_service_mode >/dev/null; then exit 1; fi
    stub_version=255 SERVICE_COMMANDS_IN_SANDBOX=1
    if transient_service_mode >/dev/null; then exit 1; fi
    SERVICE_COMMANDS_IN_SANDBOX=0

    # Legacy runner: output, exit status and $-escaping survive; the unit is cleaned up.
    export CERT_SYNC_CHANGED_DOMAINS=$'a.example.com\nb.example.com'
    # shellcheck disable=SC2016 # Expanded later by the command runner.
    run_transient_legacy 'echo "domains: $(echo "$CERT_SYNC_CHANGED_DOMAINS" | wc -l | tr -d " ")"'
    [[ "$LEGACY_OUTPUT" == "domains: 2" ]]
    [[ "$stopped" == "$started_unit" ]]
    status=0; run_transient_legacy 'echo "nginx: test failed" >&2; exit 3' || status=$?
    [[ $status == 3 && "$LEGACY_OUTPUT" == "nginx: test failed" ]]
done
echo "service compatibility tests passed"
