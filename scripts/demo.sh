#!/usr/bin/env bash
# Demo steps for the MIG cluster. Export LAMBDA_API_KEY and SSH_IDENTITY first.
# Nothing here launches or terminates an instance until up or down.
#
#   export LAMBDA_API_KEY="..."
#   export SSH_IDENTITY="$HOME/.ssh/your-lambda-key"
#   bash scripts/demo.sh
#
#   bash scripts/demo.sh capacity
#   bash scripts/demo.sh up
#   bash scripts/demo.sh page
#   bash scripts/demo.sh batch
#   bash scripts/demo.sh stopbatch
#   bash scripts/demo.sh slurm
#   bash scripts/demo.sh stopslurm
#   bash scripts/demo.sh down

demo() {
  cat <<'EOF'
Demo order. The instance bills until the last step.

  1. capacity   List a 1x A100 40 GB with capacity. Does not launch.
  2. up         scripts/up.sh --yes --mig
                Team jobs take the seven slices. The Slurm worker stays unscheduled.
                Page: http://127.0.0.1:9411
                Expect team A running 3, teams B and C running 2, one job waiting in each.
  3. page       Open that page.
  4. batch      Run the team jobs. Stops the Slurm worker first so the slices are free.
                Team A runs 3, teams B and C run 2, and one job waits in each.
  5. stopbatch  Stop the team jobs and the loader. The Slurm worker stays stopped.
  6. slurm      Submit one Slurm job that sleeps for 5 minutes.
                The page shows it under Slurm jobs while it is running.
                Slurm has registered one A100, so a second job waits.
  7. stopslurm  scripts/stop-jobs.sh slurm
                Cancels the Slurm job and stops the worker, so the slices are free.
                The controller stays up. Team jobs do not start on their own.
  8. down       scripts/stop.sh
                Terminates the instance. Guest shutdown does not stop billing.

The Slurm section appears after this install restarts the page process.
EOF
}

_DEMO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

_demo_root() {
  cd "$_DEMO_ROOT"
}

_demo_env() {
  if [[ -z "${LAMBDA_API_KEY:-}" ]]; then
    echo "error: export LAMBDA_API_KEY before running scripts/demo.sh" >&2
    exit 1
  fi
  if [[ -z "${SSH_IDENTITY:-}" ]]; then
    echo "error: export SSH_IDENTITY to the private key file registered with Lambda" >&2
    exit 1
  fi
  if [[ ! -f "$SSH_IDENTITY" ]]; then
    echo "error: SSH_IDENTITY is not a file: $SSH_IDENTITY" >&2
    exit 1
  fi
}

_demo_ip() {
  terraform -chdir=terraform output -raw public_ip
}

_demo_ssh() {
  local ip
  ip="$(_demo_ip)"
  ssh -i "$SSH_IDENTITY" -o BatchMode=yes -o IdentitiesOnly=yes -o ConnectTimeout=20 \
    "${SSH_USER:-ubuntu}@${ip}" "$@"
}

_demo_k() {
  _demo_ssh sudo /var/lib/rancher/rke2/bin/kubectl --kubeconfig /etc/rancher/rke2/rke2.yaml "$@"
}

demo_capacity() {
  _demo_root
  _demo_env
  .venv/bin/python provisioning/lambda_api.py mig-capacity
}

demo_up() {
  _demo_root
  _demo_env
  scripts/up.sh --yes --mig
}

demo_page() {
  open "http://127.0.0.1:9411"
}

demo_batch() {
  _demo_root
  _demo_env
  echo "==> stop the Slurm worker so the team jobs can take the slices"
  scripts/stop-jobs.sh slurm
  echo "==> load team jobs"
  # stopbatch deletes the Jobs and stops the loader. Copy the current loader
  # and start it again. The loop submits a team job that is not already there.
  tar -C "${_DEMO_ROOT}/cluster" -czf - kueue workloads | _demo_ssh \
    "cat > /tmp/gpu-kubernetes-platform-load.tgz && sudo mkdir -p /var/lib/gpu-kubernetes-platform && sudo tar -xzf /tmp/gpu-kubernetes-platform-load.tgz -C /var/lib/gpu-kubernetes-platform && sudo bash /var/lib/gpu-kubernetes-platform/kueue/keep-loaded.sh --mig --start"
  echo "==> waiting for the ten team jobs"
  for _ in $(seq 1 30); do
    count="$(_demo_k get jobs -A --no-headers 2>/dev/null | awk '/^team-/ { n++ } END { print n+0 }')"
    if [[ "${count:-0}" -ge 10 ]]; then
      break
    fi
    sleep 2
  done
  echo "==> team jobs"
  for ns in team-a team-b team-c; do
    echo "-- $ns"
    _demo_k -n "$ns" get jobs,pods
  done
  echo "==> slurm pods"
  _demo_k -n slurm get pods -o wide
}

demo_release() {
  _demo_root
  _demo_env
  echo "==> stop the team jobs"
  scripts/stop-jobs.sh batch
  echo "==> team jobs after stopbatch"
  for ns in team-a team-b team-c; do
    echo "-- $ns"
    _demo_k -n "$ns" get jobs,pods
  done
}

demo_slurm() {
  _demo_root
  _demo_env
  echo "==> start the Slurm worker"
  # One remote script. Separate ssh arguments get joined and the remote shell
  # brace-expands the patch JSON, so the stopped selector was never removed.
  _demo_ssh bash -s <<'EOF'
set -euo pipefail
k() { sudo /var/lib/rancher/rke2/bin/kubectl --kubeconfig /etc/rancher/rke2/rke2.yaml "$@"; }
names="$(k -n slurm get nodesets.slinky.slurm.net -o jsonpath='{range .items[*]}{.metadata.name}{"\n"}{end}')"
while IFS= read -r name; do
  [[ -z "$name" ]] && continue
  echo "clearing stopped selector on ${name}"
  k -n slurm patch nodeset "$name" --type json \
    -p '[{"op":"remove","path":"/spec/template/spec/nodeSelector/gpu-kubernetes-platform~1slurm-worker"}]' \
    || true
done <<< "$names"

echo "waiting for slurmd"
ready=0
for _ in $(seq 1 60); do
  if k -n slurm get pods -l app.kubernetes.io/name=slurmd --no-headers 2>/dev/null | awk '$3=="Running" { found=1 } END { exit found ? 0 : 1 }'; then
    ready=1
    break
  fi
  sleep 2
done
k -n slurm get pods -l app.kubernetes.io/name=slurmd -o wide || true
if [[ "$ready" -ne 1 ]]; then
  echo "error: slurmd did not start" >&2
  exit 1
fi

echo "waiting for the node to leave drain"
for _ in $(seq 1 30); do
  line="$(k -n slurm exec slurm-controller-0 -c slurmctld -- sinfo -N -h -o '%N %T' | head -1 || true)"
  echo "node=${line:-unknown}"
  node="${line%% *}"
  state="${line#* }"
  if [[ "$state" == *idle* || "$state" == *mix* || "$state" == *alloc* ]]; then
    break
  fi
  if [[ -n "$node" && "$state" == *drain* && "$state" != *\** ]]; then
    echo "resuming ${node}"
    k -n slurm exec slurm-controller-0 -c slurmctld -- scontrol update "nodename=${node}" state=resume || true
  fi
  sleep 2
done
k -n slurm exec slurm-controller-0 -c slurmctld -- sinfo -N -o '%N %P %T %G'
echo "submitting demo-sleep for 5 minutes"
k -n slurm exec slurm-controller-0 -c slurmctld -- \
  sbatch --job-name=demo-sleep --gres=gpu:1 --mem=1G --wrap='sleep 300'
k -n slurm exec slurm-controller-0 -c slurmctld -- \
  squeue -o '%.8i %.10P %.12j %.2t %.10M %R %b'
EOF
  echo "http://127.0.0.1:9411 shows this job while it is running."
}

demo_cancel() {
  _demo_root
  _demo_env
  scripts/stop-jobs.sh slurm
}

demo_down() {
  _demo_root
  _demo_env
  scripts/stop.sh
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
  set -euo pipefail
  _demo_env
  cmd="${1:-}"
  case "$cmd" in
    ""|help) demo ;;
    capacity) demo_capacity ;;
    up) demo_up ;;
    page) demo_page ;;
    batch) demo_batch ;;
    stopbatch) demo_release ;;
    slurm) demo_slurm ;;
    stopslurm) demo_cancel ;;
    down) demo_down ;;
    *)
      echo "usage: bash scripts/demo.sh [capacity|up|page|batch|stopbatch|slurm|stopslurm|down]" >&2
      exit 1
      ;;
  esac
fi
