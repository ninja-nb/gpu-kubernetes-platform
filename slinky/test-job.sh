#!/usr/bin/env bash
# Run one Slurm job that asks for a single 1g.5gb slice.
# Run this on the instance after slinky/install.sh. Does not launch an instance.
set -euo pipefail

kctl() {
  sudo /var/lib/rancher/rke2/bin/kubectl --kubeconfig /etc/rancher/rke2/rke2.yaml "$@"
}

echo "==> waiting for Slurm to register the slices"
gres=""
for _ in $(seq 1 30); do
  gres="$(kctl -n slurm exec slurm-controller-0 -c slurmctld -- sinfo -N -h -o '%G' 2>/dev/null || true)"
  echo "GRES=${gres:-unknown}"
  if [[ "$gres" == *gpu* && "$gres" != *null* ]]; then
    break
  fi
  sleep 2
done
if [[ "$gres" != *gpu* || "$gres" == *null* ]]; then
  echo "error: slurmd did not register a gpu GRES" >&2
  kctl -n slurm exec slurm-controller-0 -c slurmctld -- sinfo -N -o '%N %T %G' >&2 || true
  exit 1
fi

echo "==> Slurm nodes"
kctl -n slurm exec slurm-controller-0 -c slurmctld -- sinfo -N -o '%N %T %G'

echo "==> one slice"
kctl -n slurm exec slurm-controller-0 -c slurmctld -- \
  srun -N1 --gres=gpu:1 bash -c 'echo CUDA_VISIBLE_DEVICES=$CUDA_VISIBLE_DEVICES; if command -v nvidia-smi >/dev/null; then nvidia-smi -L; else ls -l /dev/nvidia*; fi'
