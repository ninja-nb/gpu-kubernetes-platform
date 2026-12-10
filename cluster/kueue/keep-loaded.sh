#!/usr/bin/env bash
# Keep team A, B, and C jobs in the Kueue queues. One job runs for about three
# minutes. The other two stay queued until that job finishes, then the next
# team starts. A new round is submitted only after nothing is running.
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
  k3s kubectl "$@"
}

# Apply one team's Job. The other documents stay untouched, so their suspend
# field remains whatever Kueue last set.
submit_job() {
  local ns="$1"
  python3 "${here}/one_job.py" "$jobs" "$ns" | kctl apply -f -
}

if [[ "${1:-}" == "--start" ]]; then
  if [[ -f "$pid_file" ]] && kill -0 "$(cat "$pid_file")" 2>/dev/null; then
    echo "queue loader already running, pid $(cat "$pid_file"), log ${log_file}"
  else
    setsid nohup "$0" >>"$log_file" 2>&1 </dev/null &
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
    for ns in team-a team-b team-c; do
      if ! kctl -n "$ns" get job train >/dev/null 2>&1; then
        echo "$(date -Is) ${ns}: no job, submitting"
        submit_job "$ns" || echo "$(date -Is) ${ns}: submit failed"
        continue
      fi
      succeeded="$(kctl -n "$ns" get job train -o jsonpath='{.status.succeeded}' 2>/dev/null || true)"
      failed="$(kctl -n "$ns" get job train -o jsonpath='{.status.failed}' 2>/dev/null || true)"
      if [[ -n "$succeeded" && "$succeeded" != "0" ]] || [[ -n "$failed" && "$failed" != "0" ]]; then
        echo "$(date -Is) ${ns}: job finished (succeeded=${succeeded:-0} failed=${failed:-0}), resubmitting"
        kctl -n "$ns" delete job train --wait=true || true
        kctl -n "$ns" delete workloads --all --wait=false || true
        submit_job "$ns" || echo "$(date -Is) ${ns}: resubmit failed"
      fi
    done
  fi
  echo "----- $(date -Is) queue details -----"
  kctl get clusterqueues || true
  kctl get workloads,jobs -A || true
  sleep 20
done
