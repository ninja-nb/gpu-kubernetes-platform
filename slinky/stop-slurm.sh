#!/usr/bin/env bash
# Cancel every Slurm job. Leaves the team Jobs and the Slurm pods in place.
# Run this on the instance. Does not launch or terminate an instance.
set -euo pipefail

kctl() {
  sudo /var/lib/rancher/rke2/bin/kubectl --kubeconfig /etc/rancher/rke2/rke2.yaml "$@"
}

if ! kctl -n slurm get pod slurm-controller-0 >/dev/null 2>&1; then
  echo "error: slurm-controller-0 is not installed" >&2
  exit 1
fi

ids="$(kctl -n slurm exec slurm-controller-0 -c slurmctld -- squeue -h -o '%i')"
if [[ -z "${ids//[[:space:]]/}" ]]; then
  echo "no slurm jobs"
else
  echo "cancelling slurm jobs: ${ids}"
  # ids is the squeue list, one job id per line.
  # shellcheck disable=SC2086
  kctl -n slurm exec slurm-controller-0 -c slurmctld -- scancel ${ids}
fi
echo "slurm queue:"
kctl -n slurm exec slurm-controller-0 -c slurmctld -- squeue
