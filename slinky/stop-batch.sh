#!/usr/bin/env bash
# Stop the queue loader and delete the team Jobs. Leaves Slurm in place.
# Run this on the instance. Does not launch or terminate an instance.
set -euo pipefail

kctl() {
  sudo /var/lib/rancher/rke2/bin/kubectl --kubeconfig /etc/rancher/rke2/rke2.yaml "$@"
}

pid_file="/var/run/gpu-kubernetes-platform-load.pid"
if [[ -f "$pid_file" ]]; then
  pid="$(sudo cat "$pid_file" 2>/dev/null || true)"
  if [[ -n "$pid" ]] && sudo kill -0 "$pid" 2>/dev/null; then
    echo "stopping queue loader pid ${pid}"
    sudo kill "$pid" || true
    for _ in 1 2 3 4 5 6 7 8 9 10; do
      sudo kill -0 "$pid" 2>/dev/null || break
      sleep 1
    done
    sudo kill -9 "$pid" 2>/dev/null || true
  fi
  sudo rm -f "$pid_file"
else
  echo "queue loader is not running"
fi

for ns in team-a team-b team-c; do
  if ! kctl get namespace "$ns" >/dev/null 2>&1; then
    continue
  fi
  echo "deleting jobs in ${ns}"
  kctl -n "$ns" delete jobs --all --wait=true --ignore-not-found
  kctl -n "$ns" delete workloads --all --wait=false --ignore-not-found
done
sleep 2
for ns in team-a team-b team-c; do
  if ! kctl get namespace "$ns" >/dev/null 2>&1; then
    continue
  fi
  kctl -n "$ns" delete jobs --all --wait=true --ignore-not-found
done

for _ in $(seq 1 60); do
  left=0
  for ns in team-a team-b team-c; do
    if ! kctl get namespace "$ns" >/dev/null 2>&1; then
      continue
    fi
    n="$({ kctl -n "$ns" get pods --field-selector=status.phase!=Succeeded,status.phase!=Failed --no-headers 2>/dev/null || true; } | wc -l | tr -d ' ')"
    left=$((left + n))
  done
  if [[ "$left" -eq 0 ]]; then
    echo "team pods are gone"
    exit 0
  fi
  echo "waiting for ${left} team pods to finish"
  sleep 5
done
echo "error: team pods are still running" >&2
for ns in team-a team-b team-c; do
  kctl -n "$ns" get pods >&2 || true
done
exit 1
