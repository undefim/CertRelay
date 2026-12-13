#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
export CERT_SYNC_SYSTEMD=1 SERVICE_COMMANDS_IN_SANDBOX=0
log() { :; }
systemctl() { printf 'systemd %s\n' "$stub_version"; }
for script in cert-node-agent.sh cert-node-pull.sh; do
    # shellcheck source=/dev/null
    source /dev/stdin <<< "$(sed -n '/^use_transient_service() {$/,/^}$/p' "$script")"
    stub_version=237
    use_transient_service
    stub_version=232
    if use_transient_service; then exit 1; fi
    stub_version=255
    use_transient_service
    SERVICE_COMMANDS_IN_SANDBOX=1
    if use_transient_service; then exit 1; fi
    SERVICE_COMMANDS_IN_SANDBOX=0
done
