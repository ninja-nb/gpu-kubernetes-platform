from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
QUOTAS = (ROOT / "cluster/kueue/quotas.yaml").read_text(encoding="utf-8")
JOBS = (ROOT / "cluster/workloads/teams.yaml").read_text(encoding="utf-8")
VALUES = (ROOT / "cluster/kueue/values.yaml").read_text(encoding="utf-8")


def test_one_gpu_is_nominal_and_the_other_teams_borrow():
    assert QUOTAS.count("nominalQuota: 1\n") == 1
    assert QUOTAS.count("nominalQuota: 0\n") == 6
    assert QUOTAS.count("borrowingLimit: 1\n") == 2
    assert QUOTAS.count("cohortName: gpu") == 3
    assert "kueue.x-k8s.io/v1beta2" in QUOTAS


def test_each_team_job_asks_kueue_for_one_gpu():
    assert JOBS.count('kueue.x-k8s.io/queue-name: team-a') == 1
    assert JOBS.count('kueue.x-k8s.io/queue-name: team-b') == 1
    assert JOBS.count('kueue.x-k8s.io/queue-name: team-c') == 1
    assert JOBS.count('nvidia.com/gpu: "1"') == 3
    assert JOBS.count("suspend: true") == 3


def test_unlabeled_jobs_are_not_queued():
    assert "manageJobsWithoutQueueName: false" in VALUES
