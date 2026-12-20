#!/usr/bin/env bash
# Install Kueue and submit the three team jobs on the existing instance.
# This does not launch or terminate an instance.
set -euo pipefail

root="$(cd "$(dirname "$0")/.." && pwd)"
profile="gpu"
loader_args=(--start)
if [[ "${1:-}" == "--mig" ]]; then
  profile="mig"
  loader_args=(--mig --start)
elif [[ -n "${1:-}" ]]; then
  echo "usage: scripts/install-queues.sh [--mig]" >&2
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
export TF_CLI_CONFIG_FILE="${TF_CLI_CONFIG_FILE:-${root}/terraform/dev.tfrc}"
ip="$(terraform -chdir="${root}/terraform" output -raw public_ip)"
if [[ -z "$ip" ]]; then
  echo "error: terraform output public_ip is empty" >&2
  exit 1
fi
kueue_version="$(awk -F= '$1=="KUEUE_VERSION" {print $2}' "${root}/cluster/versions.env")"
if [[ -z "$kueue_version" ]]; then
  echo "error: KUEUE_VERSION is missing from cluster/versions.env" >&2
  exit 1
fi
remote="${SSH_USER:-ubuntu}@${ip}"
ssh_opts=(
  -i "$SSH_IDENTITY"
  -o BatchMode=yes
  -o StrictHostKeyChecking=accept-new
  -o IdentitiesOnly=yes
  -o ConnectTimeout=20
)
echo "==> ${remote} installing Kueue ${kueue_version}"
# kueue_version is read on this machine and sent in the remote command on purpose.
# shellcheck disable=SC2029
tar -C "${root}/cluster" -czf - kueue workloads | ssh "${ssh_opts[@]}" "$remote" \
  "rm -rf /tmp/gpu-kubernetes-platform && mkdir -p /tmp/gpu-kubernetes-platform && tar -xzf - -C /tmp/gpu-kubernetes-platform && bash /tmp/gpu-kubernetes-platform/kueue/remote-install.sh ${kueue_version} ${profile}"
echo "==> ${remote} starting continuous queue load"
# loader_args is read on this machine and sent in the remote command on purpose.
# shellcheck disable=SC2029
tar -C "${root}/cluster" -czf - kueue workloads | ssh "${ssh_opts[@]}" "$remote" \
  "cat > /tmp/gpu-kubernetes-platform-load.tgz && sudo mkdir -p /var/lib/gpu-kubernetes-platform && sudo tar -xzf /tmp/gpu-kubernetes-platform-load.tgz -C /var/lib/gpu-kubernetes-platform && sudo bash /var/lib/gpu-kubernetes-platform/kueue/keep-loaded.sh ${loader_args[*]}"
echo "Queue page is listening on the instance at 127.0.0.1:9411. Lambda does not accept public traffic on port 9411."
