#!/usr/bin/env bash
# Require a working GPU, a Ready K3s node, and allocatable nvidia.com/gpu.
# Waits up to three minutes for the device plugin to publish the GPU.
# Does not launch or terminate an instance.
set -euo pipefail

root="$(cd "$(dirname "$0")/.." && pwd)"
if [[ -z "${SSH_IDENTITY:-}" ]]; then
  echo "error: set SSH_IDENTITY to the private key registered with Lambda" >&2
  exit 1
fi
export TF_CLI_CONFIG_FILE="${TF_CLI_CONFIG_FILE:-${root}/terraform/dev.tfrc}"
ip="$(terraform -chdir="${root}/terraform" output -raw public_ip)"
exec python3 "${root}/cluster/bootstrap.py" validate \
  --host "$ip" \
  --user "${SSH_USER:-ubuntu}" \
  --identity "$SSH_IDENTITY"
