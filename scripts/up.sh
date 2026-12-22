#!/usr/bin/env bash
# Launch or refresh the billed Lambda instance, install RKE2 and the GPU Operator,
# then require a Ready node, a ready GPUCluster, and a published GPU device.
# Safe to run again: Terraform reuses the instance in state, deploy is skipped
# when validate already passes, and the queue loader is not started twice.
#
#   export LAMBDA_API_KEY="..."
#   export SSH_IDENTITY="$HOME/.ssh/id_ed25519_github_signing"
#   scripts/up.sh          # terraform still asks before apply
#   scripts/up.sh --yes    # terraform apply -auto-approve
#   scripts/up.sh --mig    # 1x A100 40 GB, seven slices, one job past each share
# Slinky is installed after the queues. Its worker waits until the team jobs release the GPU.
#
# Billing continues until scripts/stop.sh terminates the instance.
set -euo pipefail

root="$(cd "$(dirname "$0")/.." && pwd)"
auto=0
mig=0
for arg in "$@"; do
  case "$arg" in
    --yes) auto=1 ;;
    --mig) mig=1 ;;
    *)
      echo "usage: scripts/up.sh [--yes] [--mig]" >&2
      exit 1
      ;;
  esac
done
run_mig() {
  if [[ "$mig" -eq 1 ]]; then
    "$@" --mig
  else
    "$@"
  fi
}

missing=0
if [[ -z "${LAMBDA_API_KEY:-}" ]]; then
  echo "LAMBDA_API_KEY is not set." >&2
  echo '  export LAMBDA_API_KEY="..."' >&2
  missing=1
else
  echo "LAMBDA_API_KEY is set"
fi
if [[ -z "${SSH_IDENTITY:-}" ]]; then
  echo "SSH_IDENTITY is not set." >&2
  echo "  export SSH_IDENTITY=\"\$HOME/.ssh/id_ed25519_github_signing\"" >&2
  missing=1
elif [[ ! -f "$SSH_IDENTITY" ]]; then
  echo "SSH_IDENTITY is set but is not a file: $SSH_IDENTITY" >&2
  missing=1
else
  echo "SSH_IDENTITY is set: $SSH_IDENTITY"
fi
if [[ "$missing" -eq 1 ]]; then
  exit 1
fi

echo "up.sh will run these steps:"
echo "  1. Build the local Terraform provider if it is not already built"
echo "  2. terraform init"
echo "  3. terraform apply (create the instance, or reuse the one already in state)"
echo "  4. deploy.sh, skipped when validate.sh already passes"
if [[ "$mig" -eq 1 ]]; then
  echo "  5. validate.sh --mig (require gpu-cluster ready and seven MIG devices)"
  echo "  6. install-queues.sh --mig (4, 3, and 3 jobs; one per team stays queued)"
  echo "  7. slinky/install.sh --mig (Slurm controller, worker waits for the slices)"
else
  echo "  5. validate.sh (require nvidia-smi, a Ready node, gpu-cluster ready, and one GPU device)"
  echo "  6. install-queues.sh (install Kueue if needed and keep the queues loaded)"
  echo "  7. slinky/install.sh (Slurm controller, worker waits for the GPU)"
fi
echo

config="${root}/terraform/dev.tfrc"
if [[ -n "${TF_CLI_CONFIG_FILE:-}" && "${TF_CLI_CONFIG_FILE}" != "${config}" && ! -f "${TF_CLI_CONFIG_FILE}" ]]; then
  echo "TF_CLI_CONFIG_FILE does not exist: ${TF_CLI_CONFIG_FILE}" >&2
  echo "Using ${config}" >&2
  unset TF_CLI_CONFIG_FILE
fi
export TF_CLI_CONFIG_FILE="${TF_CLI_CONFIG_FILE:-${config}}"
echo "==> Step 1/7: Build the local Terraform provider if needed"
if [[ ! -f "$TF_CLI_CONFIG_FILE" ]]; then
  "${root}/terraform/provider/install-local.sh"
else
  echo "Provider config already exists: ${TF_CLI_CONFIG_FILE}"
fi

lock="${root}/terraform/.terraform.lock.hcl"
provider_bin="$(find "${root}/terraform/provider/mirror" -type f -name 'terraform-provider-lambda_v*' -print -quit)"
if [[ -n "${provider_bin}" && -f "${lock}" && "${provider_bin}" -nt "${lock}" ]]; then
  echo "Local provider is newer than ${lock}. Removing the lock so init records the new checksum."
  rm -f "${lock}"
fi

echo "==> Step 2/7: terraform init"
terraform -chdir="${root}/terraform" init -backend=false

if [[ "$mig" -eq 1 ]]; then
  existing_id="$(terraform -chdir="${root}/terraform" output -raw instance_id 2>/dev/null || true)"
  if [[ -n "$existing_id" && "$existing_id" != "null" ]]; then
    echo "==> MIG instance ${existing_id} is already in state. Skipping the capacity check."
  else
    echo "==> MIG preflight: require the tfvars type to be a 1x A100 40 GB with capacity"
    python3 "${root}/provisioning/lambda_api.py" mig-check --tfvars "${root}/terraform/terraform.tfvars"
  fi
fi

apply_args=(-var "confirm_paid_instance=true")
# The default Lambda Stack 22.04 image ships driver 570. DRA needs 580 or newer.
if ! grep -Eq '^[[:space:]]*image_(family|id)[[:space:]]*=' "${root}/terraform/terraform.tfvars"; then
  apply_args+=(-var "image_family=lambda-stack-24-04")
fi
if [[ "$auto" -eq 1 ]]; then
  apply_args+=(-auto-approve)
  echo "==> Step 3/7: terraform apply -auto-approve (creates the instance, or leaves the existing one in place)"
else
  echo "==> Step 3/7: terraform apply (creates the instance, or leaves the existing one in place; Terraform will ask you to confirm)"
fi
terraform -chdir="${root}/terraform" apply "${apply_args[@]}"

echo "==> Step 4/7: deploy.sh — install RKE2 and the GPU Operator unless they are already ready"
if run_mig "${root}/scripts/validate.sh"; then
  if [[ "$mig" -eq 1 ]]; then
    echo "Cluster already has gpu-cluster ready and seven MIG devices. Skipping deploy."
  else
    echo "Cluster already has nvidia-smi, a Ready node, gpu-cluster ready, and one GPU device. Skipping deploy."
  fi
else
  run_mig "${root}/scripts/deploy.sh"
  if [[ "$mig" -eq 1 ]]; then
    echo "==> Step 5/7: validate.sh --mig — wait for gpu-cluster and seven MIG devices"
  else
    echo "==> Step 5/7: validate.sh — check GPU, node Ready, gpu-cluster, and one published GPU device"
  fi
  run_mig "${root}/scripts/validate.sh"
fi
echo "==> Step 6/7: install-queues.sh — install Kueue and keep the three team queues loaded"
run_mig "${root}/scripts/install-queues.sh"
echo "==> Step 7/7: slinky/install.sh — install Slurm without stopping the team jobs"
run_mig "${root}/slinky/install.sh"

ip="$(terraform -chdir="${root}/terraform" output -raw public_ip)"
echo "==> forwarding the queue page to http://127.0.0.1:9411 and the API to https://127.0.0.1:6443"
forward_port() {
  local port="$1"
  if nc -z -G 2 127.0.0.1 "${port}" >/dev/null 2>&1; then
    echo "127.0.0.1:${port} is already open"
    return
  fi
  ssh -i "$SSH_IDENTITY" -f -N \
    -L "${port}:127.0.0.1:${port}" \
    -o BatchMode=yes \
    -o ExitOnForwardFailure=yes \
    -o StrictHostKeyChecking=accept-new \
    -o IdentitiesOnly=yes \
    "${SSH_USER:-ubuntu}@${ip}"
}
forward_port 9411
forward_port 6443
price="$(terraform -chdir="${root}/terraform" output -raw price_cents_per_hour 2>/dev/null || true)"
echo
echo "THIS INSTANCE IS BILLING NOW."
echo "Public IP: ${ip}"
if [[ -n "$price" && "$price" != "null" ]]; then
  echo "Price: ${price} cents/hour until the instance is terminated."
fi
echo
echo "QUEUE DETAILS"
echo "Open this address on this machine. It refreshes every 5 seconds and includes the Slurm queue:"
echo "  http://127.0.0.1:9411"
echo "Stop one kind of work without uninstalling the other:"
if [[ "$mig" -eq 1 ]]; then
  echo "  bash scripts/demo.sh batch"
  echo "  bash scripts/demo.sh stopbatch"
  echo "  bash scripts/demo.sh slurm"
  echo "  bash scripts/demo.sh stopslurm"
else
  echo "  scripts/stop-jobs.sh batch"
  echo "  scripts/stop-jobs.sh slurm"
fi
echo "Lambda's default firewall allows inbound SSH only, so http://${ip}:9411 does not answer from the internet."
echo
if [[ "$mig" -eq 1 ]]; then
  echo "Team A runs 3 of 4 jobs. Teams B and C run 2 of 3. The extra job in each namespace stays suspended."
  echo "On the instance: nvidia-smi -L    # one A100 and seven MIG 1g.5gb devices"
  echo "Stop as soon as a running log shows a slice-sized vram_total."
else
  echo "One GPU job runs at a time. The other two teams stay queued. Finished jobs are submitted again, so the queues stay loaded."
fi
echo
echo "kubectl on this machine must use the copied kubeconfig. A browser or curl to https://127.0.0.1:6443 has no client certificate, so the API returns Unauthorized."
echo "  export KUBECONFIG=\"${root}/cluster/kubeconfig\""
echo "  kubectl get nodes"
echo
echo "The same view over SSH:"
echo "  ssh -i \"${SSH_IDENTITY}\" ${SSH_USER:-ubuntu}@${ip}"
echo "  sudo /var/lib/rancher/rke2/bin/kubectl --kubeconfig /etc/rancher/rke2/rke2.yaml get clusterqueues"
echo "  sudo /var/lib/rancher/rke2/bin/kubectl --kubeconfig /etc/rancher/rke2/rke2.yaml get workloads,jobs -A"
echo "  sudo tail -f /var/log/gpu-kubernetes-platform-load.log"
echo
echo "The load those jobs create (GPU, VRAM, CPU, memory, Ethernet), sampled every 5 seconds:"
echo "  Lambda Cloud console for this instance: https://cloud.lambda.ai/instances"
echo
echo "Stop as soon as you are done. Lambda keeps charging until you destroy it."
echo "Guest shutdown does not stop the cost. Run: scripts/stop.sh"
