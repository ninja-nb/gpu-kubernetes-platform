import importlib.util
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


def test_loader_resubmits_one_job_and_leaves_the_others_suspended_as_kueue_left_them():
    loader = (ROOT / "cluster/kueue/keep-loaded.sh").read_text(encoding="utf-8")
    assert 'apply -f "$jobs"' not in loader
    assert "one_job.py" in loader
    assert "the other teams wait until it finishes" in loader
    spec = importlib.util.spec_from_file_location("one_job", ROOT / "cluster/kueue/one_job.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    document = module.job_document(JOBS, "team-b")
    assert "namespace: team-b\n" in document
    assert "namespace: team-a" not in document
    assert "namespace: team-c" not in document
    assert document.count("suspend: true") == 1


def test_jobs_load_guest_agent_charts():
    assert "time.sleep(5)" not in JOBS
    assert JOBS.count("torch.cuda.mem_get_info") == 3
    assert JOBS.count("left @ right") == 6
    assert JOBS.count("bytearray(host_mib * 1024 * 1024)") == 3
    assert JOBS.count("https://speed.cloudflare.com/__down?bytes=25000000") == 3
    assert "daemon=True" not in JOBS
    assert JOBS.count("worker.join()") == 3
    assert JOBS.count('cpu: "8"') == 6
    assert "nominalQuota: 8\n" in QUOTAS
    assert QUOTAS.count("borrowingLimit: 8\n") == 2
    assert "nominalQuota: 48Gi\n" in QUOTAS
    assert QUOTAS.count("borrowingLimit: 48Gi\n") == 2
