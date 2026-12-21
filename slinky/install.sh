#!/usr/bin/env bash
# Install Slinky on the instance already in Terraform state.
# Does not stop team jobs and does not launch or terminate an instance.
# slinky/install.sh --test only reruns the one-slice Slurm job.
set -euo pipefail

root="$(cd "$(dirname "$0")/.." && pwd)"
profile="gpu"
action="install"
for arg in "$@"; do
  case "$arg" in
    --mig) profile="mig" ;;
    --test) action="test" ;;
    *)
      echo "usage: slinky/install.sh [--mig] [--test]" >&2
      exit 1
      ;;
  esac
done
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
if [[ "$action" == "test" ]]; then
  remote_script="test-job.sh"
  remote_args=""
  echo "==> ${remote} running the Slinky test job"
else
  remote_script="remote-install.sh"
  remote_args="$profile"
  echo "==> ${remote} installing Slinky (${profile})"
fi
tar -C "${root}" -czf - slinky cluster/kueue/queue_page.py | ssh "${ssh_opts[@]}" "$remote" \
  "rm -rf /tmp/slinky /tmp/cluster && tar -xzf - -C /tmp && bash /tmp/slinky/${remote_script} ${remote_args}"
