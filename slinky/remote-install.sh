#!/usr/bin/env bash
# Stop the team jobs, then install Slinky against the MIG slices.
# Run this on the instance. Does not launch or terminate an instance.
set -euo pipefail

here="$(cd "$(dirname "$0")" && pwd)"
# shellcheck disable=SC1091
source "${here}/versions.env"

kctl() {
  sudo /var/lib/rancher/rke2/bin/kubectl --kubeconfig /etc/rancher/rke2/rke2.yaml "$@"
}

mig_slices() {
  kctl get resourceslices.resource.k8s.io -o go-template='{{range .items}}{{if eq .spec.driver "gpu.nvidia.com"}}{{range .spec.devices}}{{with index .attributes "type"}}{{.string}}{{end}} {{with index .attributes "profile"}}{{.string}}{{end}}{{"\n"}}{{end}}{{end}}{{end}}' \
    | awk '$1 == "mig" && $2 == "1g.5gb" { count++ } END { print count + 0 }'
}

stop_loader() {
  local pid_file="/var/run/gpu-kubernetes-platform-load.pid"
  local pid
  if [[ ! -f "$pid_file" ]]; then
    echo "queue loader is not running"
    return
  fi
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
}

stop_team_jobs() {
  local ns
  stop_loader
  for ns in team-a team-b team-c; do
    if ! kctl get namespace "$ns" >/dev/null 2>&1; then
      continue
    fi
    echo "deleting jobs in ${ns}"
    kctl -n "$ns" delete jobs --all --wait=true --ignore-not-found
    kctl -n "$ns" delete workloads --all --wait=false --ignore-not-found
  done
  # The loader may have submitted one more job while it was being killed.
  sleep 2
  for ns in team-a team-b team-c; do
    if ! kctl get namespace "$ns" >/dev/null 2>&1; then
      continue
    fi
    kctl -n "$ns" delete jobs --all --wait=true --ignore-not-found
  done
  for _ in $(seq 1 60); do
    local left=0 n
    for ns in team-a team-b team-c; do
      if ! kctl get namespace "$ns" >/dev/null 2>&1; then
        continue
      fi
      n="$({ kctl -n "$ns" get pods --field-selector=status.phase!=Succeeded,status.phase!=Failed --no-headers 2>/dev/null || true; } | wc -l | tr -d ' ')"
      left=$((left + n))
    done
    if [[ "$left" -eq 0 ]]; then
      echo "team pods are gone"
      return
    fi
    echo "waiting for ${left} team pods to finish"
    sleep 5
  done
  echo "error: team pods are still using the slices" >&2
  for ns in team-a team-b team-c; do
    kctl -n "$ns" get pods >&2 || true
  done
  exit 1
}

install_slinky() {
  local slices="$1"
  local rendered
  rendered="$(mktemp)"
  sed "s/0 # SLINKY_MIG_SLICES/${slices} # SLINKY_MIG_SLICES/" "${here}/values.yaml" >"$rendered"

  echo "installing cert-manager ${CERT_MANAGER_VERSION}"
  sudo helm upgrade --install cert-manager oci://quay.io/jetstack/charts/cert-manager \
    --version "${CERT_MANAGER_VERSION}" \
    --namespace cert-manager --create-namespace \
    --set crds.enabled=true \
    --kubeconfig /etc/rancher/rke2/rke2.yaml \
    --wait --timeout 5m

  echo "installing slurm-operator ${SLINKY_VERSION}"
  sudo helm upgrade --install slurm-operator-crds oci://ghcr.io/slinkyproject/charts/slurm-operator-crds \
    --version "${SLINKY_VERSION}" \
    --kubeconfig /etc/rancher/rke2/rke2.yaml
  sudo helm upgrade --install slurm-operator oci://ghcr.io/slinkyproject/charts/slurm-operator \
    --version "${SLINKY_VERSION}" \
    --namespace slinky --create-namespace \
    --kubeconfig /etc/rancher/rke2/rke2.yaml \
    --wait --timeout 5m

  echo "installing slurm chart ${SLINKY_VERSION} with ${slices} slices"
  sudo helm upgrade --install slurm oci://ghcr.io/slinkyproject/charts/slurm \
    --version "${SLINKY_VERSION}" \
    --namespace slurm --create-namespace \
    --values "$rendered" \
    --kubeconfig /etc/rancher/rke2/rke2.yaml
  rm -f "$rendered"

  echo "waiting for slurmd"
  for _ in $(seq 1 60); do
    if kctl -n slurm get pods -l app.kubernetes.io/name=slurmd --no-headers 2>/dev/null | grep -q .; then
      break
    fi
    sleep 5
  done
  kctl -n slurm wait pod -l app.kubernetes.io/name=slurmd --for=condition=Ready --timeout=600s
  kctl -n slurm get pods
}

slices="$(mig_slices)"
if [[ "$slices" -lt 1 ]]; then
  echo "error: no gpu.nvidia.com devices with type=mig and profile=1g.5gb. Run scripts/up.sh --mig first." >&2
  exit 1
fi
echo "found ${slices} 1g.5gb slices"
stop_team_jobs
install_slinky "$slices"
bash "${here}/test-job.sh"
