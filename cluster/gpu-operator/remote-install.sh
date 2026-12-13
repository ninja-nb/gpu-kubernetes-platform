#!/usr/bin/env bash
# Run on the GPU instance after RKE2 is Ready. Uses the host NVIDIA driver.
set -euo pipefail

values_file="${1:?values file}"
helm_version="${2:?helm version}"
operator_version="${3:?operator version}"

if [[ ! -f "$values_file" ]]; then
  echo "error: values file not found: $values_file" >&2
  exit 1
fi

if ! command -v helm >/dev/null 2>&1 || ! helm version --short | grep -F -q "$helm_version"; then
  echo "installing helm ${helm_version}"
  tmp="$(mktemp -d)"
  curl -fsSL "https://get.helm.sh/helm-${helm_version}-linux-amd64.tar.gz" | tar -xz -C "$tmp"
  sudo install -m 0755 "${tmp}/linux-amd64/helm" /usr/local/bin/helm
  rm -rf "$tmp"
else
  echo "helm ${helm_version} already installed"
fi

if ! sudo helm repo list 2>/dev/null | grep -q '^nvidia[[:space:]]'; then
  echo "adding nvidia helm repo"
  sudo helm repo add nvidia https://helm.ngc.nvidia.com/nvidia
fi
echo "updating helm repos"
sudo helm repo update
echo "installing gpu-operator ${operator_version}; waiting until the pods are ready"
sudo helm upgrade --install gpu-operator nvidia/gpu-operator \
  --namespace gpu-operator \
  --create-namespace \
  --version "$operator_version" \
  --values "$values_file" \
  --kubeconfig /etc/rancher/rke2/rke2.yaml \
  --wait \
  --timeout 15m &
helm_pid=$!
elapsed=0
while kill -0 "$helm_pid" 2>/dev/null; do
  sleep 5
  elapsed=$((elapsed + 5))
  if kill -0 "$helm_pid" 2>/dev/null && ((elapsed % 30 == 0)); then
    echo "gpu-operator install still running (${elapsed}s)"
  fi
done
wait "$helm_pid"
