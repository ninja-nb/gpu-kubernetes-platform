#!/usr/bin/env bash
# Install pinned Kueue and the one-GPU cohort. Does not launch an instance.
set -euo pipefail

kueue_version="${1:?kueue version}"
here="$(cd "$(dirname "$0")" && pwd)"
root="$(cd "${here}/.." && pwd)"

echo "installing kueue ${kueue_version}"
sudo helm upgrade --install kueue "oci://registry.k8s.io/kueue/charts/kueue" \
  --version "${kueue_version}" \
  --namespace kueue-system \
  --create-namespace \
  --values "${here}/values.yaml" \
  --kubeconfig /etc/rancher/k3s/k3s.yaml \
  --wait \
  --timeout 5m
echo "waiting for kueue-controller-manager"
sudo k3s kubectl wait deploy/kueue-controller-manager -n kueue-system --for=condition=available --timeout=5m
echo "applying gpu cohort"
sudo k3s kubectl apply -f "${here}/quotas.yaml"
echo "submitting team training jobs"
present=0
for ns in team-a team-b team-c; do
  if sudo k3s kubectl -n "$ns" get job train >/dev/null 2>&1; then
    present=$((present + 1))
  fi
done
if [[ "$present" -eq 3 ]]; then
  echo "team jobs already present"
else
  sudo k3s kubectl apply -f "${root}/workloads/teams.yaml"
fi
echo "workloads:"
sudo k3s kubectl get workloads -A
echo "jobs:"
sudo k3s kubectl get jobs -A
