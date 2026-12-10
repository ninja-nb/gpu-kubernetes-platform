#!/usr/bin/env bash
# Stop everything this repo started: drop local SSH sessions to the instance,
# then terraform destroy so Lambda stops billing. Guest shutdown does not.
#
#   export LAMBDA_API_KEY="..."
#   scripts/stop.sh
set -euo pipefail

root="$(cd "$(dirname "$0")/.." && pwd)"
if [[ -n "${1:-}" ]]; then
  echo "usage: scripts/stop.sh" >&2
  exit 1
fi

if [[ -z "${LAMBDA_API_KEY:-}" ]]; then
  echo "error: export LAMBDA_API_KEY before running stop.sh" >&2
  exit 1
fi

echo "stop.sh will run these steps:"
echo "  1. Build the local Terraform provider if it is not already built"
echo "  2. terraform init"
echo "  3. Close local SSH sessions to the instance"
echo "  4. terraform destroy -auto-approve (terminate the instance and remove it from state)"
echo "  5. Remove cluster/kubeconfig (the next up.sh writes a new one)"
echo

export TF_CLI_CONFIG_FILE="${TF_CLI_CONFIG_FILE:-${root}/terraform/dev.tfrc}"
echo "==> Step 1/5: Build the local Terraform provider if needed"
if [[ ! -f "$TF_CLI_CONFIG_FILE" ]]; then
  "${root}/terraform/provider/install-local.sh"
else
  echo "Provider config already exists: ${TF_CLI_CONFIG_FILE}"
fi

echo "==> Step 2/5: terraform init"
terraform -chdir="${root}/terraform" init -backend=false

echo "==> Step 3/5: Close local SSH sessions to the instance"
ip="$(terraform -chdir="${root}/terraform" output -raw public_ip 2>/dev/null || true)"
if [[ -n "$ip" && "$ip" != "null" ]]; then
  echo "Closing SSH sessions to ${ip}"
  escaped="${ip//./\\.}"
  pkill -f "ssh .*${escaped}" 2>/dev/null || true
else
  echo "No public IP in Terraform state; nothing to disconnect"
fi

echo "==> Step 4/5: terraform destroy -auto-approve (terminates the instance and removes it from state)"
terraform -chdir="${root}/terraform" destroy -auto-approve

kubeconfig="${root}/cluster/kubeconfig"
echo "==> Step 5/5: remove ${kubeconfig}"
if [[ -f "$kubeconfig" ]]; then
  rm -f "$kubeconfig"
  echo "Removed cluster/kubeconfig. The next scripts/up.sh copies a new one from the new instance."
else
  echo "cluster/kubeconfig is already absent"
fi
echo "==> stopped. Terraform infrastructure is destroyed. Billing for this instance has stopped."
