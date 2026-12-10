#!/usr/bin/env bash
# Wrapper to run sequential, TUN-bypassing multi-region/zone AWS Lightsail proxy benchmarks.
# Loads optional local overrides from scripts/.env if present.
#
# Examples:
#   ./run-zone-benchmark.sh --dry-run
#   ./run-zone-benchmark.sh --regions SG JP KR HK --discover-zones
#   ./run-zone-benchmark.sh --zones ap-northeast-1a ap-east-1a
#   ./run-zone-benchmark.sh --bbr-mode compare --resume
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ENV_FILE="${SCRIPT_DIR}/.env"

if [[ -f "${ENV_FILE}" ]]; then
  set -a
  # shellcheck disable=SC1090
  source "${ENV_FILE}"
  set +a
fi

for cmd in python3 aws curl ssh ssh-keygen; do
  if ! command -v "${cmd}" >/dev/null 2>&1; then
    echo "Error: required command '${cmd}' not found in PATH." >&2
    exit 1
  fi
done

if ! command -v sing-box >/dev/null 2>&1 && [[ ! -x /opt/homebrew/bin/sing-box ]] && [[ ! -x /usr/local/bin/sing-box ]]; then
  echo "Error: 'sing-box' not found. Install via 'brew install sing-box' or set SINGBOX_BIN." >&2
  exit 1
fi

exec python3 "${SCRIPT_DIR}/lightsail_zone_benchmark.py" "$@"
