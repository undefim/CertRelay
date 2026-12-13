#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."

# shellcheck source=/dev/null
source /dev/stdin <<< "$(sed -n '/^resolve_domain_names_from_ids() {$/,/^}$/p' cert-node-agent.sh)"
# shellcheck disable=SC2034 # Used by the sourced resolver.
declare -A DOMAIN_NAMES_BY_ID=([known]=example.com)

mapfile -t resolved < <(resolve_domain_names_from_ids "")
[[ ${#resolved[@]} -eq 0 ]]
mapfile -t resolved < <(resolve_domain_names_from_ids "missing")
[[ ${#resolved[@]} -eq 0 ]]
mapfile -t resolved < <(resolve_domain_names_from_ids "missing,known")
[[ ${#resolved[@]} -eq 1 && ${resolved[0]} == example.com ]]

# Idle maintenance is opt-in and excludes assignments explicitly deleted on the node.
# shellcheck source=/dev/null
source /dev/stdin <<< "$(sed -n '/^main() {$/,/^}$/p' cert-node-agent.sh)"
work="$(mktemp -d)"
trap 'rm -rf -- "$work"' EXIT
export CERT_BASE_DIR="$work"
# shellcheck disable=SC2034 # Read by the sourced agent main function.
declare -A ROLLBACK_HELD=() DOMAIN_IDS=([example.com]=known [removed.example.com]=removed)
# shellcheck disable=SC2034 # Read by the sourced agent main function.
DOMAINS=(example.com removed.example.com)
# shellcheck disable=SC2034 # Read by the sourced agent main function.
COMMAND_ROWS=()
log() { :; }
node_heartbeat() { :; }
load_assignments() { :; }
load_commands() { :; }
process_sync_command() {
    [[ $# == 3 && -z "$1" && "$2" == known && "$3" == example.com ]] || exit 1
    touch "$work/sync"
}
mkdir "$work/example.com"
touch "$work/example.com/cert.sha256"
CERT_AUTO_REPAIR=0 main
[[ ! -e "$work/sync" ]]
CERT_AUTO_REPAIR=1 main
[[ -f "$work/sync" ]]
