#!/usr/bin/env bash
# Stop one kind of work on the instance already in Terraform state.
# Does not launch or terminate an instance, and does not uninstall Slurm or Kueue.
#
#   scripts/stop-jobs.sh batch   # stop the loader and delete the team Jobs
#   scripts/stop-jobs.sh slurm   # scancel every Slurm job and stop the worker
set -euo pipefail

root="$(cd "$(dirname "$0")/.." && pwd)"
case "${1:-}" in
  batch) remote_script="stop-batch.sh" ;;
  slurm) remote_script="stop-slurm.sh" ;;
  *)
    echo "usage: scripts/stop-jobs.sh batch|slurm" >&2
    exit 1
    ;;
esac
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
remote="${SSH_USER:-ubuntu}@${ip}"
ssh_opts=(
  -i "$SSH_IDENTITY"
  -o BatchMode=yes
  -o StrictHostKeyChecking=accept-new
  -o IdentitiesOnly=yes
  -o ConnectTimeout=20
)
echo "==> ${remote} stopping ${1} jobs"
# remote_script is chosen locally; it must expand before ssh.
# shellcheck disable=SC2029
tar -C "${root}" -czf - slinky | ssh "${ssh_opts[@]}" "$remote" \
  "rm -rf /tmp/slinky && tar -xzf - -C /tmp && bash /tmp/slinky/${remote_script}"
