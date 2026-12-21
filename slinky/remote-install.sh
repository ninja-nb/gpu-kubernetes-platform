#!/usr/bin/env bash
# Install Slinky. Leaves the team Jobs running. The worker pod stays Pending
# until those jobs release the GPU. Run this on the instance.
# Does not launch or terminate an instance.
set -euo pipefail

here="$(cd "$(dirname "$0")" && pwd)"
profile="${1:-gpu}"
# shellcheck disable=SC1091
source "${here}/versions.env"

if [[ "$profile" != "gpu" && "$profile" != "mig" ]]; then
  echo "usage: remote-install.sh [gpu|mig]" >&2
  exit 1
fi

kctl() {
  sudo /var/lib/rancher/rke2/bin/kubectl --kubeconfig /etc/rancher/rke2/rke2.yaml "$@"
}

mig_slices() {
  kctl get resourceslices.resource.k8s.io -o go-template='{{range .items}}{{if eq .spec.driver "gpu.nvidia.com"}}{{range .spec.devices}}{{with index .attributes "type"}}{{.string}}{{end}} {{with index .attributes "profile"}}{{.string}}{{end}}{{"\n"}}{{end}}{{end}}{{end}}' \
    | awk '$1 == "mig" && $2 == "1g.5gb" { count++ } END { print count + 0 }'
}

refresh_queue_page() {
  local page_src="/tmp/cluster/kueue/queue_page.py"
  local dest="/var/lib/gpu-kubernetes-platform/kueue/queue_page.py"
  local pid_file="/var/run/gpu-kubernetes-platform-queue-page.pid"
  local log_file="/var/log/gpu-kubernetes-platform-load.log"
  local pid
  if [[ ! -f "$page_src" || ! -d /var/lib/gpu-kubernetes-platform/kueue ]]; then
    echo "queue page is not installed yet"
    return
  fi
  sudo cp "$page_src" "$dest"
  if [[ -f "$pid_file" ]]; then
    pid="$(sudo cat "$pid_file" 2>/dev/null || true)"
    if [[ -n "$pid" ]]; then
      sudo kill "$pid" 2>/dev/null || true
    fi
    sudo rm -f "$pid_file"
  fi
  sudo bash -c "setsid nohup python3 '$dest' >>'$log_file' 2>&1 </dev/null & echo \$! > '$pid_file'"
  echo "queue page restarted, pid $(sudo cat "$pid_file")"
}

install_charts() {
  local values="$1"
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

  echo "installing slurm chart ${SLINKY_VERSION}"
  sudo helm upgrade --install slurm oci://ghcr.io/slinkyproject/charts/slurm \
    --version "${SLINKY_VERSION}" \
    --namespace slurm --create-namespace \
    --values "$values" \
    --kubeconfig /etc/rancher/rke2/rke2.yaml

  echo "waiting for the slurm controller"
  kctl -n slurm wait pod/slurm-controller-0 --for=condition=Ready --timeout=300s
  kctl -n slurm get pods
}

values="$(mktemp)"
if [[ "$profile" == "mig" ]]; then
  slices="$(mig_slices)"
  if [[ "$slices" -lt 1 ]]; then
    echo "error: no gpu.nvidia.com devices with type=mig and profile=1g.5gb" >&2
    exit 1
  fi
  echo "found ${slices} 1g.5gb slices"
  sed "s/0 # SLINKY_MIG_SLICES/${slices} # SLINKY_MIG_SLICES/" "${here}/values.yaml" >"$values"
else
  cp "${here}/values-gpu.yaml" "$values"
fi
install_charts "$values"
rm -f "$values"
refresh_queue_page
echo "Team jobs are still installed. The Slurm worker takes the GPU after scripts/stop-jobs.sh batch."
