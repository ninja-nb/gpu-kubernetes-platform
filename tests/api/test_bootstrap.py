from pathlib import Path

import pytest

import bootstrap
from bootstrap import ClusterError, Host

ROOT = Path(__file__).resolve().parents[2]
KUBECONFIG = """apiVersion: v1
clusters:
- cluster:
    certificate-authority-data: YWJj
    server: https://147.224.42.231:6443
  name: default
contexts: []
current-context: default
"""


def test_versions_are_pinned():
    versions = bootstrap.load_versions()
    assert versions["K3S_VERSION"] == "v1.37.3+k3s1"
    assert versions["HELM_VERSION"] == "v3.19.4"
    assert versions["GPU_OPERATOR_VERSION"] == "v26.7.3"


def test_k3s_api_stays_reachable_by_pods_and_blocks_public_6443():
    config = bootstrap.k3s_config_text()
    bootstrap.assert_api_is_local(config)
    assert 'tls-san:\n  - "127.0.0.1"' in config
    assert "bind-address" not in config
    assert "traefik" in config
    assert "servicelb" in config


def test_localhost_bind_is_rejected():
    with pytest.raises(ClusterError):
        bootstrap.assert_api_is_local('bind-address: "127.0.0.1"\n')


def test_rewrite_kubeconfig_points_at_the_tunnel():
    rewritten = bootstrap.rewrite_kubeconfig(KUBECONFIG)
    assert "server: https://127.0.0.1:6443" in rewritten
    assert "147.224.42.231" not in rewritten
    assert "certificate-authority-data: YWJj" in rewritten


def test_rewrite_kubeconfig_rejects_an_empty_file():
    with pytest.raises(ClusterError):
        bootstrap.rewrite_kubeconfig("   ")


def test_gpu_operator_values_keep_the_host_driver():
    values = (ROOT / "cluster/gpu-operator/values.yaml").read_text(encoding="utf-8")
    script = bootstrap.upload_values_script(values)
    assert "enabled: false" in script
    assert "/run/k3s/containerd/containerd.sock" in script
    with pytest.raises(ClusterError):
        bootstrap.upload_values_script("driver:\n  enabled: true\n")


def test_cli_accepts_host_and_identity_after_the_subcommand():
    args = bootstrap.build_parser().parse_args(
        ["install", "--host", "203.0.113.10", "--identity", "/keys/id"]
    )
    assert args.command == "install"
    assert args.host == "203.0.113.10"
    assert args.user == "ubuntu"
    assert args.identity == "/keys/id"


def test_ssh_argv_does_not_prompt_and_uses_the_identity():
    argv = bootstrap.ssh_argv(Host("203.0.113.10", "ubuntu", "/keys/id"))
    assert argv[:4] == ["ssh", "-i", "/keys/id", "-o"]
    assert "BatchMode=yes" in argv
    assert "IdentitiesOnly=yes" in argv
    assert argv[-4:] == ["ubuntu@203.0.113.10", "bash", "-s", "--"]


class FakeRunner:
    def __init__(self) -> None:
        self.calls: list[tuple[list[str], str | None]] = []

    def __call__(self, argv: list[str], script: str | None, timeout: float) -> str:
        self.calls.append((argv, script))
        text = script or ""
        if text.startswith("nvidia-smi -L"):
            return "GPU 0: NVIDIA A10\n"
        if "get.k3s.io" in text:
            assert argv[-1] == "v1.37.3+k3s1"
            return "node Ready\n"
        if "GPU_OPERATOR_VALUES" in text:
            assert "enabled: false" in text
            return ""
        if "helm upgrade --install gpu-operator" in text:
            assert argv[-3:] == ["/tmp/gpu-operator-values.yaml", "v3.19.4", "v26.7.3"]
            return "deployed\n"
        if "k3s.yaml" in text:
            return KUBECONFIG
        if "nvidia.com/mig.config=all-1g.5gb" in text:
            return ""
        raise AssertionError(text)


def test_install_logs_each_step(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    bootstrap.install(Host("203.0.113.10", "ubuntu", "/keys/id"), FakeRunner(), tmp_path / "kubeconfig")
    err = capsys.readouterr().err
    assert "==> ubuntu@203.0.113.10 checking GPU" in err
    assert "==> installing K3s v1.37.3+k3s1" in err
    assert "==> uploading GPU Operator values" in err
    assert "==> installing GPU Operator v26.7.3" in err
    assert f"==> writing kubeconfig {tmp_path / 'kubeconfig'}" in err
    assert "finished in" in err


def test_install_checks_the_gpu_before_k3s_and_writes_a_local_kubeconfig(tmp_path: Path):
    runner = FakeRunner()
    destination = tmp_path / "kubeconfig"
    bootstrap.install(Host("203.0.113.10", "ubuntu", "/keys/id"), runner, destination)
    assert [call[1].splitlines()[0] for call in runner.calls] == [
        "nvidia-smi -L",
        "#!/usr/bin/env bash",
        "cat > /tmp/gpu-operator-values.yaml <<'GPU_OPERATOR_VALUES'",
        "#!/usr/bin/env bash",
        "sudo cat /etc/rancher/k3s/k3s.yaml",
    ]
    written = destination.read_text(encoding="utf-8")
    assert "server: https://127.0.0.1:6443" in written
    assert destination.stat().st_mode & 0o777 == 0o600


def test_install_stops_when_nvidia_smi_lists_no_gpu(tmp_path: Path):
    def runner(argv: list[str], script: str | None, timeout: float) -> str:
        return "no devices\n"

    with pytest.raises(ClusterError, match="did not list a GPU"):
        bootstrap.install(Host("203.0.113.10", "ubuntu", "/keys/id"), runner, tmp_path / "kubeconfig")


def test_validate_waits_for_the_device_plugin_to_publish_a_gpu():
    assert "attempt" in bootstrap.VALIDATE_SCRIPT
    assert "sleep 10" in bootstrap.VALIDATE_SCRIPT


def test_validate_requires_a_ready_node_and_a_gpu():
    report = "nvidia_smi=ok\nnode_ready=true\ngpu_allocatable=1\n"
    bootstrap.validate_report_ok(bootstrap.parse_validate_report(report))
    with pytest.raises(ClusterError, match="allocatable"):
        bootstrap.validate_report_ok({"nvidia_smi": "ok", "node_ready": "true", "gpu_allocatable": "0"})


def test_mig_install_labels_the_node_and_keeps_the_host_driver(tmp_path: Path):
    values = (ROOT / "cluster/gpu-operator/values-mig.yaml").read_text(encoding="utf-8")
    assert "strategy: mixed" in values
    script = bootstrap.upload_values_script(values)
    assert "enabled: false" in script
    runner = FakeRunner()
    bootstrap.install(Host("203.0.113.10", "ubuntu", "/keys/id"), runner, tmp_path / "kubeconfig", mig=True)
    uploaded = next(call[1] for call in runner.calls if call[1] and "GPU_OPERATOR_VALUES" in call[1])
    assert "strategy: mixed" in uploaded
    label = bootstrap.LABEL_MIG_SCRIPT
    assert label.index("systemctl stop lambda-guest-agent.service") < label.index(
        "nvidia.com/mig.config=all-1g.5gb"
    )
    assert "systemctl start nvidia-persistenced" in label
    assert any(call[1] and "nvidia.com/mig.config=all-1g.5gb" in call[1] for call in runner.calls)


def test_mig_validate_requires_seven_slices():
    report = "node_ready=true\nnvidia_smi=ok\nmig_listed=true\nmig_state=success\nmig_allocatable=7\n"
    bootstrap.validate_report_ok(bootstrap.parse_validate_report(report, mig=True), mig=True)
    with pytest.raises(ClusterError, match="7 MIG slices"):
        bootstrap.validate_report_ok(
            {
                "nvidia_smi": "ok",
                "node_ready": "true",
                "mig_listed": "true",
                "mig_state": "success",
                "mig_allocatable": "1",
            },
            mig=True,
        )
    assert "mig-1g\\.5gb" in bootstrap.VALIDATE_MIG_SCRIPT
    assert "sleep 10" in bootstrap.VALIDATE_MIG_SCRIPT
    validate = bootstrap.VALIDATE_MIG_SCRIPT
    assert validate.index('"$slices" == "7"') < validate.index("systemctl start lambda-guest-agent.service")
