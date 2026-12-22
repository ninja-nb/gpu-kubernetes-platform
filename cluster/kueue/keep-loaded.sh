#!/usr/bin/env bash
# Keep team A, B, and C jobs in the Kueue queues. One job runs for a random
# 10 to 15 seconds. The other two stay queued until that job finishes, then the next
# team starts. A new round is submitted only after nothing is running.
# Pass --mig to resubmit a finished team while the other slices are still busy.
# Only that team's document is applied. teams.yaml sets suspend: true on every
# job, and applying the whole file suspends the job Kueue already admitted.
# Does not launch or terminate an instance.
set -uo pipefail

here="$(cd "$(dirname "$0")" && pwd)"
root="$(cd "${here}/.." && pwd)"
jobs="${root}/workloads/teams.yaml"
pid_file="/var/run/gpu-kubernetes-platform-load.pid"
page_pid_file="/var/run/gpu-kubernetes-platform-queue-page.pid"
log_file="/var/log/gpu-kubernetes-platform-load.log"
page="${here}/queue_page.py"

kctl() {
  sudo /var/lib/rancher/rke2/bin/kubectl --kubeconfig /etc/rancher/rke2/rke2.yaml "$@"
}

# Apply one team's Job. The other documents stay untouched, so their suspend
# field remains whatever Kueue last set.
mig=0
if [[ "${1:-}" == "--mig" ]]; then
  mig=1
  shift
fi

# team-a owns 3 slices and submits 4 jobs. team-b and team-c own 2 and submit 3.
mig_job_names() {
  local ns="$1" count i
  case "$ns" in
    team-a) count=4 ;;
    team-b|team-c) count=3 ;;
    *) return 1 ;;
  esac
  for i in $(seq 1 "$count"); do
    echo "train-${i}"
  done
}

submit_job() {
  local ns="$1" name="${2:-train}"
  if [[ "$mig" -eq 1 ]]; then
    python3 "${here}/one_job.py" --mig "$jobs" "$ns" "$name" | kctl apply -f -
  else
    python3 "${here}/one_job.py" "$jobs" "$ns" | kctl apply -f -
  fi
}

refresh_one() {
  local ns="$1" name="$2" succeeded failed uid
  if ! kctl -n "$ns" get job "$name" >/dev/null 2>&1; then
    echo "$(date -Is) ${ns}/${name}: no job, submitting"
    submit_job "$ns" "$name" || echo "$(date -Is) ${ns}/${name}: submit failed"
    return
  fi
  succeeded="$(kctl -n "$ns" get job "$name" -o jsonpath='{.status.succeeded}' 2>/dev/null || true)"
  failed="$(kctl -n "$ns" get job "$name" -o jsonpath='{.status.failed}' 2>/dev/null || true)"
  if [[ -n "$succeeded" && "$succeeded" != "0" ]] || [[ -n "$failed" && "$failed" != "0" ]]; then
    echo "$(date -Is) ${ns}/${name}: job finished (succeeded=${succeeded:-0} failed=${failed:-0}), resubmitting"
    if [[ "$mig" -eq 1 ]]; then
      uid="$(kctl -n "$ns" get job "$name" -o jsonpath='{.metadata.uid}' 2>/dev/null || true)"
      kctl -n "$ns" delete job "$name" --wait=true || true
      if [[ -n "$uid" ]]; then
        kctl -n "$ns" delete workloads -l "kueue.x-k8s.io/job-uid=${uid}" --wait=false || true
      fi
    else
      kctl -n "$ns" delete job "$name" --wait=true || true
      kctl -n "$ns" delete workloads --all --wait=false || true
    fi
    submit_job "$ns" "$name" || echo "$(date -Is) ${ns}/${name}: resubmit failed"
  fi
}

refresh_finished() {
  local ns name
  for ns in team-a team-b team-c; do
    if [[ "$mig" -eq 1 ]]; then
      for name in $(mig_job_names "$ns"); do
        refresh_one "$ns" "$name"
      done
    else
      refresh_one "$ns" train
    fi
  done
}

if [[ "${1:-}" == "--start" ]]; then
  if [[ -f "$pid_file" ]] && kill -0 "$(cat "$pid_file")" 2>/dev/null; then
    echo "queue loader already running, pid $(cat "$pid_file"), log ${log_file}"
  else
    if [[ "$mig" -eq 1 ]]; then
      setsid nohup "$0" --mig >>"$log_file" 2>&1 </dev/null &
    else
      setsid nohup "$0" >>"$log_file" 2>&1 </dev/null &
    fi
    echo $! >"$pid_file"
    echo "queue loader started, pid $(cat "$pid_file"), log ${log_file}"
  fi
  if [[ -f "$page_pid_file" ]] && kill -0 "$(cat "$page_pid_file")" 2>/dev/null; then
    echo "queue page already running, pid $(cat "$page_pid_file"), http://0.0.0.0:9411"
  else
    setsid nohup python3 "$page" >>"$log_file" 2>&1 </dev/null &
    echo $! >"$page_pid_file"
    echo "queue page started, pid $(cat "$page_pid_file"), http://0.0.0.0:9411"
  fi
  exit 0
fi

echo "queue loader pid $$ keeping team-a, team-b, and team-c loaded"
while true; do
  if [[ "$mig" -eq 1 ]]; then
    refresh_finished
  else
    running=""
    for ns in team-a team-b team-c; do
      active="$(kctl -n "$ns" get job train -o jsonpath='{.status.active}' 2>/dev/null || true)"
      if [[ -n "$active" && "$active" != "0" ]]; then
        running="$ns"
      fi
    done
    if [[ -n "$running" ]]; then
      echo "$(date -Is) ${running} is running; the other teams wait until it finishes"
    else
      refresh_finished
    fi
  fi
  echo "----- $(date -Is) queue details -----"
  kctl get clusterqueues || true
  kctl get workloads,jobs -A || true
  sleep 20
done
