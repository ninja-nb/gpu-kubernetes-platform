#!/usr/bin/env bash
# Cancel every Slurm job and stop the worker pods so they release the GPU.
# The controller stays up. The team Jobs are not submitted again.
# Run this on the instance. Does not launch or terminate an instance.
set -euo pipefail

kctl() {
  sudo /var/lib/rancher/rke2/bin/kubectl --kubeconfig /etc/rancher/rke2/rke2.yaml "$@"
}

# DaemonSet mode ignores replicas. A selector that matches no node
# drops the worker pods and keeps the NodeSet, so the next slurm step can clear it.
pause_selector="gpu-kubernetes-platform/slurm-worker"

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

echo "stopping slurm workers"
names="$(kctl -n slurm get nodesets.slinky.slurm.net -o jsonpath='{range .items[*]}{.metadata.name}{"\n"}{end}')"
if [[ -z "${names//[[:space:]]/}" ]]; then
  echo "no slurm workers"
  exit 0
fi
while IFS= read -r name; do
  [[ -z "$name" ]] && continue
  echo "stopping worker ${name}"
  kctl -n slurm patch nodeset "$name" --type merge \
    -p "{\"spec\":{\"template\":{\"spec\":{\"nodeSelector\":{\"${pause_selector}\":\"stopped\"}}}}}"
done <<< "$names"

for _ in $(seq 1 60); do
  # Match slurmd only. slurm-restapi does not contain "restd", so a name filter
  # counted that pod as a worker and waited until the script failed.
  left="$({ kctl -n slurm get pods -l app.kubernetes.io/name=slurmd --no-headers 2>/dev/null || true; } | awk 'END { print NR+0 }')"
  if [[ "$left" -eq 0 ]]; then
    echo "slurm workers are gone. The controller is still running."
    kctl -n slurm get pods
    exit 0
  fi
  echo "waiting for ${left} slurm worker pods to finish"
  kctl -n slurm get pods -l app.kubernetes.io/name=slurmd --no-headers || true
  sleep 5
done
echo "error: slurm workers are still running" >&2
kctl -n slurm get pods >&2 || true
exit 1
