#!/usr/bin/env bash
# Thin repo-level wrapper delegating to the canonical skill scripts in
# .agents/skills/lightsail-zone-benchmark/scripts/.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SKILL_SCRIPTS_DIR="$(cd "${SCRIPT_DIR}/../../.agents/skills/lightsail-zone-benchmark/scripts" && pwd)"

# Also load optional scripts/benchmark/.env if the user placed one here
if [[ -f "${SCRIPT_DIR}/.env" ]]; then
  set -a
  # shellcheck disable=SC1091
  source "${SCRIPT_DIR}/.env"
  set +a
fi

exec "${SKILL_SCRIPTS_DIR}/run-zone-benchmark.sh" "$@"
