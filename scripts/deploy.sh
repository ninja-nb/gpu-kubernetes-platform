#!/usr/bin/env bash
# Install K3s and the GPU Operator on the instance Terraform already created.
# This does not launch or terminate an instance.
set -euo pipefail

root="$(cd "$(dirname "$0")/.." && pwd)"
if [[ -z "${SSH_IDENTITY:-}" ]]; then
  echo "error: set SSH_IDENTITY to the private key registered with Lambda" >&2
  exit 1
fi
if [[ ! -f "$SSH_IDENTITY" ]]; then
  echo "error: SSH_IDENTITY is not a file: $SSH_IDENTITY" >&2
  exit 1
fi
export TF_CLI_CONFIG_FILE="${TF_CLI_CONFIG_FILE:-${root}/terraform/dev.tfrc}"
ip="$(terraform -chdir="${root}/terraform" output -raw public_ip)"
if [[ -z "$ip" ]]; then
  echo "error: terraform output public_ip is empty" >&2
  exit 1
fi
exec python3 "${root}/cluster/bootstrap.py" install \
  --host "$ip" \
  --user "${SSH_USER:-ubuntu}" \
  --identity "$SSH_IDENTITY"
