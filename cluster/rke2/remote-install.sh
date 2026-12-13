#!/usr/bin/env bash
# Run on the GPU instance over SSH. Installs pinned RKE2.
# Pods must reach the API at the cluster service IP, so the server listens on
# all interfaces. Ports 6443 and 9345 are then dropped for every source except
# localhost, the pod and service networks, and this host. Does not launch or
# terminate the instance.
set -euo pipefail

version="${1:?rke2 version}"
mig=0
if [[ "${2:-}" == "mig" ]]; then
  mig=1
elif [[ -n "${2:-}" ]]; then
  echo "error: second argument must be mig" >&2
  exit 1
fi

kctl() {
  sudo /var/lib/rancher/rke2/bin/kubectl --kubeconfig /etc/rancher/rke2/rke2.yaml "$@"
}

# Count 1g.5gb devices. grep -c exits 1 when the count is zero.
mig_slice_count() {
  nvidia-smi -L 2>/dev/null | grep -c 'MIG 1g.5gb' || true
}

# Kubernetes, the guest agent, and nvidia-persistenced all keep the GPU open.
# The driver will not reset the card for a MIG mode change while any of them do.
release_gpu_clients() {
  if systemctl cat rke2-server.service >/dev/null 2>&1; then
    sudo systemctl stop rke2-server
  fi
  if systemctl cat lambda-guest-agent.service >/dev/null 2>&1; then
    sudo systemctl stop lambda-guest-agent.service
  fi
  if systemctl cat nvidia-persistenced.service >/dev/null 2>&1; then
    sudo systemctl stop nvidia-persistenced.service
  fi
  if command -v fuser >/dev/null 2>&1 && [[ -e /dev/nvidia0 ]]; then
    sudo fuser -k /dev/nvidia0 /dev/nvidiactl /dev/nvidia-uvm >/dev/null 2>&1 || true
  fi
}

enable_mig_before_kubernetes() {
  echo "partitioning the A100 into seven 1g.5gb slices before Kubernetes starts"
  count="$(mig_slice_count)"
  count="${count:-0}"
  if [[ "$count" -ne 7 ]]; then
    release_gpu_clients
    if ! nvidia-smi --query-gpu=mig.mode.current --format=csv,noheader | grep -q Enabled; then
      sudo nvidia-smi -mig 1
      sudo nvidia-smi --gpu-reset
    fi
    sudo nvidia-smi mig -dci || true
    sudo nvidia-smi mig -dgi || true
    sudo nvidia-smi mig -cgi 1g.5gb,1g.5gb,1g.5gb,1g.5gb,1g.5gb,1g.5gb,1g.5gb -C
    count="$(mig_slice_count)"
    count="${count:-0}"
  fi
  if [[ "$count" -ne 7 ]]; then
    echo "error: expected 7 MIG 1g.5gb devices before starting Kubernetes" >&2
    nvidia-smi -L >&2 || true
    exit 1
  fi
  # The device plugin needs the persistence daemon, and the mode change is already done.
  sudo systemctl start nvidia-persistenced
}

if ! command -v nvidia-smi >/dev/null 2>&1; then
  echo "error: nvidia-smi is not on this host" >&2
  exit 1
fi
nvidia-smi -L

config_dir="/etc/rancher/rke2"
config_file="${config_dir}/config.yaml"
tmp_config="$(mktemp)"
trap 'rm -f "$tmp_config"' EXIT
cat >"$tmp_config" <<'EOF'
write-kubeconfig-mode: "600"
tls-san:
  - "127.0.0.1"
disable:
  - rke2-ingress-nginx
EOF

sudo mkdir -p "$config_dir"
changed=0
if ! sudo cmp -s "$tmp_config" "$config_file"; then
  sudo cp "$tmp_config" "$config_file"
  sudo chmod 644 "$config_file"
  changed=1
fi

installed=0
if ! command -v rke2 >/dev/null 2>&1 || ! rke2 --version | grep -F -q "$version"; then
  echo "installing rke2 ${version}"
  curl -sfL https://get.rke2.io | sudo INSTALL_RKE2_VERSION="$version" sh -
  installed=1
else
  echo "rke2 ${version} already installed"
fi

sudo tee /usr/local/sbin/rke2-api-firewall.sh >/dev/null <<'EOF'
#!/bin/bash
# Drop public access to the Kubernetes API and the RKE2 supervisor port.
# Pods, services, localhost, and this host stay allowed.
set -euo pipefail
iptables -N RKE2_API 2>/dev/null || iptables -F RKE2_API
iptables -A RKE2_API -s 127.0.0.0/8 -j ACCEPT
iptables -A RKE2_API -s 10.42.0.0/16 -j ACCEPT
iptables -A RKE2_API -s 10.43.0.0/16 -j ACCEPT
for addr in $(hostname -I); do
  iptables -A RKE2_API -s "$addr" -j ACCEPT
done
iptables -A RKE2_API -j DROP
iptables -C INPUT -p tcp --dport 6443 -j RKE2_API 2>/dev/null || iptables -I INPUT 1 -p tcp --dport 6443 -j RKE2_API
iptables -C INPUT -p tcp --dport 9345 -j RKE2_API 2>/dev/null || iptables -I INPUT 1 -p tcp --dport 9345 -j RKE2_API
EOF
sudo chmod 755 /usr/local/sbin/rke2-api-firewall.sh
sudo tee /etc/systemd/system/rke2-api-firewall.service >/dev/null <<'EOF'
[Unit]
Description=Drop public access to the RKE2 API and supervisor ports
After=network-online.target
Before=rke2-server.service

[Service]
Type=oneshot
ExecStart=/usr/local/sbin/rke2-api-firewall.sh
RemainAfterExit=yes

[Install]
WantedBy=multi-user.target
EOF
sudo systemctl daemon-reload
sudo systemctl enable --now rke2-api-firewall.service
echo "kubernetes API firewall applied"

# The installer does not start RKE2. Config is already on disk, so this is the first start.
# MIG mode changes require a GPU reset. Do that before this start, while no pod can hold the card.
if [[ "$mig" -eq 1 ]]; then
  enable_mig_before_kubernetes
fi
sudo systemctl enable --now rke2-server
if [[ "$changed" -eq 1 && "$installed" -eq 0 ]]; then
  echo "rke2 config changed; restarting rke2-server"
  sudo systemctl restart rke2-server
fi

ready=0
for attempt in $(seq 1 60); do
  if kctl get nodes --no-headers 2>/dev/null | grep -q ' Ready'; then
    ready=1
    break
  fi
  echo "waiting for rke2 node Ready (${attempt}/60)"
  sleep 5
done
if [[ "$ready" -ne 1 ]]; then
  echo "error: rke2 node did not become Ready" >&2
  exit 1
fi
kctl taint nodes --all node-role.kubernetes.io/control-plane:NoSchedule- || true
kctl taint nodes --all node-role.kubernetes.io/etcd:NoExecute- || true
kctl get nodes
