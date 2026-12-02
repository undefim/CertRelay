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
