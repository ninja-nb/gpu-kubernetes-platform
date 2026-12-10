#!/usr/bin/env bash
# Run on the GPU instance after K3s is Ready. Uses the host NVIDIA driver.
set -euo pipefail

values_file="${1:?values file}"
helm_version="${2:?helm version}"
operator_version="${3:?operator version}"

if [[ ! -f "$values_file" ]]; then
  echo "error: values file not found: $values_file" >&2
  exit 1
fi

if ! command -v helm >/dev/null 2>&1 || ! helm version --short | grep -F -q "$helm_version"; then
  tmp="$(mktemp -d)"
  curl -fsSL "https://get.helm.sh/helm-${helm_version}-linux-amd64.tar.gz" | tar -xz -C "$tmp"
  sudo install -m 0755 "${tmp}/linux-amd64/helm" /usr/local/bin/helm
  rm -rf "$tmp"
fi

if ! sudo helm repo list 2>/dev/null | grep -q '^nvidia[[:space:]]'; then
  sudo helm repo add nvidia https://helm.ngc.nvidia.com/nvidia
fi
sudo helm repo update
sudo helm upgrade --install gpu-operator nvidia/gpu-operator \
  --namespace gpu-operator \
  --create-namespace \
  --version "$operator_version" \
  --values "$values_file" \
  --kubeconfig /etc/rancher/k3s/k3s.yaml \
  --wait \
  --timeout 15m
