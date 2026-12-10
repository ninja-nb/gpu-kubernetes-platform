#!/usr/bin/env bash
# Launch or refresh the billed Lambda instance, install K3s and the GPU Operator,
# then require a Ready node with an allocatable GPU.
#
#   export LAMBDA_API_KEY="..."
#   export SSH_IDENTITY="$HOME/.ssh/id_ed25519_github_signing"
#   scripts/up.sh          # terraform still asks before apply
#   scripts/up.sh --yes    # terraform apply -auto-approve
#
# Billing continues until scripts/stop.sh terminates the instance.
set -euo pipefail

root="$(cd "$(dirname "$0")/.." && pwd)"
auto=0
if [[ "${1:-}" == "--yes" ]]; then
  auto=1
elif [[ -n "${1:-}" ]]; then
  echo "usage: scripts/up.sh [--yes]" >&2
  exit 1
fi

if [[ -z "${LAMBDA_API_KEY:-}" ]]; then
  echo "error: export LAMBDA_API_KEY before running up.sh" >&2
  exit 1
fi
if [[ -z "${SSH_IDENTITY:-}" ]]; then
  echo "error: set SSH_IDENTITY to the private key registered with Lambda" >&2
  exit 1
fi
if [[ ! -f "$SSH_IDENTITY" ]]; then
  echo "error: SSH_IDENTITY is not a file: $SSH_IDENTITY" >&2
  exit 1
fi

echo "up.sh will run these steps:"
echo "  1. Build the local Terraform provider if it is not already built"
echo "  2. terraform init"
echo "  3. terraform apply (launches one billed Lambda GPU instance)"
echo "  4. deploy.sh (install K3s and the GPU Operator over SSH)"
echo "  5. validate.sh (require nvidia-smi, a Ready node, and nvidia.com/gpu)"
echo "  6. install-queues.sh (install Kueue and keep resubmitting team jobs)"
echo

export TF_CLI_CONFIG_FILE="${TF_CLI_CONFIG_FILE:-${root}/terraform/dev.tfrc}"
echo "==> Step 1/6: Build the local Terraform provider if needed"
if [[ ! -f "$TF_CLI_CONFIG_FILE" ]]; then
  "${root}/terraform/provider/install-local.sh"
else
  echo "Provider config already exists: ${TF_CLI_CONFIG_FILE}"
fi

echo "==> Step 2/6: terraform init"
terraform -chdir="${root}/terraform" init -backend=false

apply_args=(-var "confirm_paid_instance=true")
if [[ "$auto" -eq 1 ]]; then
  apply_args+=(-auto-approve)
  echo "==> Step 3/6: terraform apply -auto-approve (this launches a billed instance)"
else
  echo "==> Step 3/6: terraform apply (this launches a billed instance; Terraform will ask you to confirm)"
fi
terraform -chdir="${root}/terraform" apply "${apply_args[@]}"

echo "==> Step 4/6: deploy.sh — install K3s and the GPU Operator on the instance"
"${root}/scripts/deploy.sh"
echo "==> Step 5/6: validate.sh — check GPU, node Ready, and allocatable nvidia.com/gpu"
"${root}/scripts/validate.sh"
echo "==> Step 6/6: install-queues.sh — install Kueue and keep the three team queues loaded"
"${root}/scripts/install-queues.sh"

ip="$(terraform -chdir="${root}/terraform" output -raw public_ip)"
price="$(terraform -chdir="${root}/terraform" output -raw price_cents_per_hour 2>/dev/null || true)"
echo
echo "THIS INSTANCE IS BILLING NOW."
echo "Public IP: ${ip}"
if [[ -n "$price" && "$price" != "null" ]]; then
  echo "Price: ${price} cents/hour until the instance is terminated."
fi
echo
echo "QUEUE DETAILS"
echo "Open this address to see who is admitted and who is waiting. It refreshes every 5 seconds:"
echo "  http://${ip}:9411"
echo
echo "One GPU job runs at a time. The other two teams stay queued. Finished jobs are submitted again, so the queues stay loaded."
echo
echo "The same view over SSH:"
echo "  ssh -i \"${SSH_IDENTITY}\" ${SSH_USER:-ubuntu}@${ip}"
echo "  sudo k3s kubectl get clusterqueues"
echo "  sudo k3s kubectl get workloads,jobs -A"
echo "  sudo tail -f /var/log/lambda-gpu-platform-load.log"
echo
echo "The load those jobs create (GPU, VRAM, CPU, memory, Ethernet), sampled every 5 seconds:"
echo "  Lambda Cloud console for this instance: https://cloud.lambda.ai/instances"
echo
echo "Stop as soon as you are done. Lambda keeps charging until you destroy it."
echo "Guest shutdown does not stop the cost. Run: scripts/stop.sh"
