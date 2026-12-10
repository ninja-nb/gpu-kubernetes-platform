#!/usr/bin/env bash
# Run on the GPU instance. Installs pinned K3s with the API bound to localhost.
# Does not open the Kubernetes API port and does not launch or terminate the instance.
set -euo pipefail

k3s_version="${1:?k3s version}"

if ! command -v nvidia-smi >/dev/null 2>&1; then
  echo "error: nvidia-smi is not on this host" >&2
  exit 1
fi
nvidia-smi -L

config_dir="/etc/rancher/k3s"
config_file="${config_dir}/config.yaml"
tmp_config="$(mktemp)"
trap 'rm -f "$tmp_config"' EXIT
cat >"$tmp_config" <<'EOF'
write-kubeconfig-mode: "600"
tls-san:
  - "127.0.0.1"
bind-address: "127.0.0.1"
disable:
  - traefik
  - servicelb
EOF

sudo mkdir -p "$config_dir"
changed=0
if ! sudo cmp -s "$tmp_config" "$config_file"; then
  sudo cp "$tmp_config" "$config_file"
  sudo chmod 644 "$config_file"
  changed=1
fi

installed=0
if ! command -v k3s >/dev/null 2>&1 || ! k3s --version | grep -F -q "$k3s_version"; then
  curl -sfL https://get.k3s.io | sudo INSTALL_K3S_VERSION="$k3s_version" sh -
  installed=1
fi

if [[ "$changed" -eq 1 && "$installed" -eq 0 ]]; then
  sudo systemctl restart k3s
fi

ready=0
for _ in $(seq 1 60); do
  if sudo k3s kubectl get nodes --no-headers 2>/dev/null | grep -q ' Ready'; then
    ready=1
    break
  fi
  sleep 5
done
if [[ "$ready" -ne 1 ]]; then
  echo "error: k3s node did not become Ready" >&2
  exit 1
fi
sudo k3s kubectl get nodes
