#!/usr/bin/env bash
# Run on the GPU instance. Installs pinned K3s.
# Pods must reach the API at the cluster service IP, so the server listens on
# all interfaces. Port 6443 is then dropped for every source except localhost,
# the pod and service networks, and this host. Does not launch or terminate the instance.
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
  echo "installing k3s ${k3s_version}"
  curl -sfL https://get.k3s.io | sudo INSTALL_K3S_VERSION="$k3s_version" sh -
  installed=1
else
  echo "k3s ${k3s_version} already installed"
fi

if [[ "$changed" -eq 1 && "$installed" -eq 0 ]]; then
  echo "k3s config changed; restarting k3s"
  sudo systemctl restart k3s
fi

sudo tee /usr/local/sbin/k3s-api-firewall.sh >/dev/null <<'EOF'
#!/bin/bash
# Drop public access to the Kubernetes API. Pods, services, localhost, and this host stay allowed.
set -euo pipefail
iptables -N K3S_API 2>/dev/null || iptables -F K3S_API
iptables -A K3S_API -s 127.0.0.0/8 -j ACCEPT
iptables -A K3S_API -s 10.42.0.0/16 -j ACCEPT
iptables -A K3S_API -s 10.43.0.0/16 -j ACCEPT
for addr in $(hostname -I); do
  iptables -A K3S_API -s "$addr" -j ACCEPT
done
iptables -A K3S_API -j DROP
iptables -C INPUT -p tcp --dport 6443 -j K3S_API 2>/dev/null || iptables -I INPUT 1 -p tcp --dport 6443 -j K3S_API
EOF
sudo chmod 755 /usr/local/sbin/k3s-api-firewall.sh
sudo tee /etc/systemd/system/k3s-api-firewall.service >/dev/null <<'EOF'
[Unit]
Description=Drop public access to the K3s API port
After=network-online.target
Before=k3s.service

[Service]
Type=oneshot
ExecStart=/usr/local/sbin/k3s-api-firewall.sh
RemainAfterExit=yes

[Install]
WantedBy=multi-user.target
EOF
sudo systemctl daemon-reload
sudo systemctl enable --now k3s-api-firewall.service
echo "kubernetes API firewall applied"

ready=0
for attempt in $(seq 1 60); do
  if sudo k3s kubectl get nodes --no-headers 2>/dev/null | grep -q ' Ready'; then
    ready=1
    break
  fi
  echo "waiting for k3s node Ready (${attempt}/60)"
  sleep 5
done
if [[ "$ready" -ne 1 ]]; then
  echo "error: k3s node did not become Ready" >&2
  exit 1
fi
sudo k3s kubectl get nodes
