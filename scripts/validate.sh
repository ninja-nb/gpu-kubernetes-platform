#!/usr/bin/env bash
# Require a working GPU, a Ready RKE2 node, and allocatable nvidia.com/gpu.
# Waits up to three minutes for the device plugin to publish the GPU.
# With --mig, wait up to ten minutes for seven nvidia.com/mig-1g.5gb slices.
# Does not launch or terminate an instance.
set -euo pipefail

root="$(cd "$(dirname "$0")/.." && pwd)"
mig=0
if [[ "${1:-}" == "--mig" ]]; then
  mig=1
elif [[ -n "${1:-}" ]]; then
  echo "usage: scripts/validate.sh [--mig]" >&2
  exit 1
fi
if [[ -z "${SSH_IDENTITY:-}" ]]; then
  echo "error: set SSH_IDENTITY to the private key registered with Lambda" >&2
  exit 1
fi
export TF_CLI_CONFIG_FILE="${TF_CLI_CONFIG_FILE:-${root}/terraform/dev.tfrc}"
ip="$(terraform -chdir="${root}/terraform" output -raw public_ip)"
args=(validate --host "$ip" --user "${SSH_USER:-ubuntu}" --identity "$SSH_IDENTITY")
if [[ "$mig" -eq 1 ]]; then
  args+=(--mig)
fi
exec python3 "${root}/cluster/bootstrap.py" "${args[@]}"
