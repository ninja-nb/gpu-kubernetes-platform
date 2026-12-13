#!/usr/bin/env bash
# Show nvidia-smi and the RKE2 node on the existing instance. Does not change it.
set -euo pipefail

root="$(cd "$(dirname "$0")/.." && pwd)"
if [[ -z "${SSH_IDENTITY:-}" ]]; then
  echo "error: set SSH_IDENTITY to the private key registered with Lambda" >&2
  exit 1
fi
export TF_CLI_CONFIG_FILE="${TF_CLI_CONFIG_FILE:-${root}/terraform/dev.tfrc}"
ip="$(terraform -chdir="${root}/terraform" output -raw public_ip)"
exec python3 "${root}/cluster/bootstrap.py" status \
  --host "$ip" \
  --user "${SSH_USER:-ubuntu}" \
  --identity "$SSH_IDENTITY"
