#!/usr/bin/env bash
# Install pinned Kueue and the one-GPU cohort. Does not launch an instance.
set -euo pipefail

kueue_version="${1:?kueue version}"
profile="${2:-gpu}"
here="$(cd "$(dirname "$0")" && pwd)"
root="$(cd "${here}/.." && pwd)"
if [[ "$profile" != "gpu" && "$profile" != "mig" ]]; then
  echo "error: profile must be gpu or mig" >&2
  exit 1
fi
quotas="${here}/quotas.yaml"
jobs="${root}/workloads/teams.yaml"
if [[ "$profile" == "mig" ]]; then
  quotas="${here}/quotas-mig.yaml"
fi

kctl() {
  sudo /var/lib/rancher/rke2/bin/kubectl --kubeconfig /etc/rancher/rke2/rke2.yaml "$@"
}

echo "installing kueue ${kueue_version}"
sudo helm upgrade --install kueue "oci://registry.k8s.io/kueue/charts/kueue" \
  --version "${kueue_version}" \
  --namespace kueue-system \
  --create-namespace \
  --values "${here}/values.yaml" \
  --kubeconfig /etc/rancher/rke2/rke2.yaml \
  --wait \
  --timeout 5m
echo "waiting for kueue-controller-manager"
kctl wait deploy/kueue-controller-manager -n kueue-system --for=condition=available --timeout=5m
echo "applying ${profile} cohort"
kctl apply -f "${quotas}"
echo "submitting team training jobs"
if [[ "$profile" == "mig" ]]; then
  # Apply one missing Job at a time. Applying the whole file sets suspend: true
  # on a job Kueue already admitted.
  for ns in team-a team-b team-c; do
    if [[ "$ns" == "team-a" ]]; then
      count=4
    else
      count=3
    fi
    for i in $(seq 1 "$count"); do
      name="train-${i}"
      if kctl -n "$ns" get job "$name" >/dev/null 2>&1; then
        echo "${ns}/${name} already present"
        continue
      fi
      python3 "${here}/one_job.py" --mig "${root}/workloads/teams.yaml" "$ns" "$name" | kctl apply -f -
    done
  done
else
  present=0
  for ns in team-a team-b team-c; do
    if kctl -n "$ns" get job train >/dev/null 2>&1; then
      present=$((present + 1))
    fi
  done
  if [[ "$present" -eq 3 ]]; then
    echo "team jobs already present"
  else
    kctl apply -f "${jobs}"
  fi
fi
echo "workloads:"
kctl get workloads -A
echo "jobs:"
kctl get jobs -A
