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
    assert versions["RKE2_VERSION"] == "v1.37.3+rke2r1"
    assert "K3S_VERSION" not in versions
    assert versions["HELM_VERSION"] == "v3.19.4"
    assert versions["GPU_OPERATOR_VERSION"] == "v26.7.3"
    assert versions["KUEUE_VERSION"] == "0.21.0"
    assert versions["PYTORCH_IMAGE"] == "pytorch/pytorch:2.6.0-cuda12.6-cudnn9-runtime"


def test_rke2_api_stays_reachable_by_pods_and_blocks_public_6443_and_9345():
    config = bootstrap.rke2_config_text()
    bootstrap.assert_api_is_local(config)
    assert 'tls-san:\n  - "127.0.0.1"' in config
    assert "bind-address" not in config
    assert "rke2-ingress-nginx" in config
    assert "traefik" not in config
    assert "servicelb" not in config
    assert "canal" not in config
    assert "coredns" not in config
    script = (ROOT / "cluster/rke2/remote-install.sh").read_text(encoding="utf-8")
    assert "https://get.rke2.io" in script
    assert "get.k3s.io" not in script
    assert "--dport 6443" in script
    assert "--dport 9345" in script
    assert "node-role.kubernetes.io/control-plane:NoSchedule-" in script
    assert "node-role.kubernetes.io/etcd:NoExecute-" in script
    cloud_init = (ROOT / "provisioning/cloud-init.yaml").read_text(encoding="utf-8")
    assert "get.rke2.io" not in cloud_init
    assert "get.k3s.io" not in cloud_init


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
    for name in ("values.yaml", "values-mig.yaml"):
        values = (ROOT / "cluster/gpu-operator" / name).read_text(encoding="utf-8")
        assert "clusterPolicy:\n  deployCR: false" in values
        assert "gpuCluster:\n  deployCR: true" in values
        assert "computeDomains:\n    enabled: false" in values
        assert "nvidiaDriverCRD" not in values
        assert "DynamicMIG" not in values
        assert "strategy: mixed" not in values
        script = bootstrap.upload_values_script(values)
        assert "enabled: false" in script
        assert "/var/lib/rancher/rke2/agent/etc/containerd/config.toml" in script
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
        if "driver_version" in text:
            return "580.0\n"
        if "get.rke2.io" in text:
            if argv[-1] == "mig":
                assert argv[-2] == "v1.37.3+rke2r1"
            else:
                assert argv[-1] == "v1.37.3+rke2r1"
            return "node Ready\n"
        if "GPU_OPERATOR_VALUES" in text:
            assert "enabled: false" in text
            return ""
        if "helm upgrade --install gpu-operator" in text:
            assert argv[-3:] == ["/tmp/gpu-operator-values.yaml", "v3.19.4", "v26.7.3"]
            return "deployed\n"
        if "kind: DeviceClass" in text:
            return ""
        if "rke2.yaml" in text:
            return KUBECONFIG
        if "nvidia.com/mig.config=all-1g.5gb" in text:
            return ""
        raise AssertionError(text)


def test_install_logs_each_step(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    bootstrap.install(Host("203.0.113.10", "ubuntu", "/keys/id"), FakeRunner(), tmp_path / "kubeconfig")
    err = capsys.readouterr().err
    assert "==> ubuntu@203.0.113.10 checking GPU" in err
    assert "==> installing RKE2 v1.37.3+rke2r1" in err
    assert "==> uploading GPU Operator values" in err
    assert "==> installing GPU Operator v26.7.3" in err
    assert f"==> writing kubeconfig {tmp_path / 'kubeconfig'}" in err
    assert "finished in" in err


def test_install_checks_the_gpu_before_rke2_and_writes_a_local_kubeconfig(tmp_path: Path):
    runner = FakeRunner()
    destination = tmp_path / "kubeconfig"
    bootstrap.install(Host("203.0.113.10", "ubuntu", "/keys/id"), runner, destination)
    assert [call[1].splitlines()[0] for call in runner.calls] == [
        "nvidia-smi -L",
        "nvidia-smi --query-gpu=driver_version --format=csv,noheader",
        "#!/usr/bin/env bash",
        "cat > /tmp/gpu-operator-values.yaml <<'GPU_OPERATOR_VALUES'",
        "#!/usr/bin/env bash",
        "set -euo pipefail",
        "sudo cat /etc/rancher/rke2/rke2.yaml",
    ]
    deviceclass = next(call[1] for call in runner.calls if call[1] and "kind: DeviceClass" in call[1])
    assert "name: nvidia-gpu" in deviceclass
    assert "extendedResourceName: nvidia.com/gpu" in deviceclass
    assert 'device.driver == "gpu.nvidia.com" && device.attributes["gpu.nvidia.com"].type == "gpu"' in deviceclass
    assert 'type == "mig"' not in deviceclass
    written = destination.read_text(encoding="utf-8")
    assert "server: https://127.0.0.1:6443" in written
    assert destination.stat().st_mode & 0o777 == 0o600


def test_install_stops_when_nvidia_smi_lists_no_gpu(tmp_path: Path):
    def runner(argv: list[str], script: str | None, timeout: float) -> str:
        return "no devices\n"

    with pytest.raises(ClusterError, match="did not list a GPU"):
        bootstrap.install(Host("203.0.113.10", "ubuntu", "/keys/id"), runner, tmp_path / "kubeconfig")


def test_install_stops_when_the_driver_is_older_than_580(tmp_path: Path):
    calls: list[str] = []

    def runner(argv: list[str], script: str | None, timeout: float) -> str:
        text = script or ""
        calls.append(text)
        if text.startswith("nvidia-smi -L"):
            return "GPU 0: NVIDIA A10\n"
        if "driver_version" in text:
            return "575.57.08\n"
        raise AssertionError(text)

    with pytest.raises(ClusterError, match="does not replace the Lambda driver"):
        bootstrap.install(Host("203.0.113.10", "ubuntu", "/keys/id"), runner, tmp_path / "kubeconfig")
    assert calls
    assert all("get.rke2.io" not in text for text in calls)


def test_validate_waits_for_a_resourceslice_gpu():
    assert "seq 1 18" in bootstrap.VALIDATE_SCRIPT
    assert "sleep 10" in bootstrap.VALIDATE_SCRIPT
    assert "resourceslices.resource.k8s.io" in bootstrap.VALIDATE_SCRIPT
    assert "gpu.nvidia.com" in bootstrap.VALIDATE_SCRIPT
    assert "gpucluster gpu-cluster" in bootstrap.VALIDATE_SCRIPT
    assert ".status.allocatable" not in bootstrap.VALIDATE_SCRIPT
    assert "seq 1 18" in bootstrap.VALIDATE_MIG_SCRIPT
    assert "sleep 10" in bootstrap.VALIDATE_MIG_SCRIPT
    assert "nvidia-dra-driver-kubelet-plugin" in bootstrap.VALIDATE_MIG_SCRIPT
    assert 'count_devices gpu.nvidia.com mig 1g.5gb' in bootstrap.VALIDATE_MIG_SCRIPT
    assert ".status.allocatable" not in bootstrap.VALIDATE_MIG_SCRIPT


def test_validate_requires_a_ready_gpucluster_and_a_device():
    report = "nvidia_smi=ok\nnode_ready=true\ngpucluster_ready=true\ngpu_devices=1\n"
    bootstrap.validate_report_ok(bootstrap.parse_validate_report(report))
    with pytest.raises(ClusterError, match="GPUCluster"):
        bootstrap.validate_report_ok(
            {"nvidia_smi": "ok", "node_ready": "true", "gpucluster_ready": "false", "gpu_devices": "1"}
        )
    with pytest.raises(ClusterError, match="device count is 0"):
        bootstrap.validate_report_ok(
            {"nvidia_smi": "ok", "node_ready": "true", "gpucluster_ready": "true", "gpu_devices": "0"}
        )


def test_mig_install_applies_the_slice_deviceclass_and_keeps_the_host_driver(tmp_path: Path):
    values = (ROOT / "cluster/gpu-operator/values-mig.yaml").read_text(encoding="utf-8")
    assert "strategy: mixed" not in values
    assert "clusterPolicy:\n  deployCR: false" in values
    assert "gpuCluster:\n  deployCR: true" in values
    assert "computeDomains:\n    enabled: false" in values
    assert "dcgmExporter:\n  enabled: false" in values
    assert "/var/lib/rancher/rke2/agent/etc/containerd/config.toml" in values
    assert "/run/k3s/containerd/containerd.sock" in values
    script = bootstrap.upload_values_script(values)
    assert "enabled: false" in script
    runner = FakeRunner()
    bootstrap.install(Host("203.0.113.10", "ubuntu", "/keys/id"), runner, tmp_path / "kubeconfig", mig=True)
    uploaded = next(call[1] for call in runner.calls if call[1] and "GPU_OPERATOR_VALUES" in call[1])
    assert "strategy: mixed" not in uploaded
    assert "deployCR: false" in uploaded
    install = (ROOT / "cluster/rke2/remote-install.sh").read_text(encoding="utf-8")
    assert install.index("systemctl stop rke2-server") < install.index("nvidia-smi -mig 1")
    assert install.index("nvidia-smi -mig 1") < install.index("systemctl start nvidia-persistenced")
    assert install.index("systemctl start nvidia-persistenced") < install.index("systemctl enable --now rke2-server")
    assert "migManager" not in values
    rke2_call = next(call for call in runner.calls if call[1] and "get.rke2.io" in call[1])
    assert rke2_call[0][-2:] == ["v1.37.3+rke2r1", "mig"]
    assert not any(call[1] and "nvidia.com/mig.config" in call[1] for call in runner.calls)
    mig_class = next(call[1] for call in runner.calls if call[1] and "name: nvidia-mig-1g-5gb" in call[1])
    assert "extendedResourceName: nvidia.com/mig-1g.5gb" in mig_class
    assert 'device.driver == "gpu.nvidia.com" && device.attributes["gpu.nvidia.com"].type == "mig" && device.attributes["gpu.nvidia.com"].profile == "1g.5gb"' in mig_class
    assert 'device.driver == "mig.nvidia.com"' not in mig_class
    assert any(call[1] and "name: nvidia-gpu" in call[1] for call in runner.calls)


def test_mig_validate_requires_seven_devices():
    report = (
        "node_ready=true\nnvidia_smi=ok\ngpucluster_ready=false\ndra_driver_ready=true\n"
        "gpu_devices=0\nmig_listed=true\nmig_devices=7\n"
    )
    bootstrap.validate_report_ok(bootstrap.parse_validate_report(report, mig=True), mig=True)
    with pytest.raises(ClusterError, match="DRA driver"):
        bootstrap.validate_report_ok(
            {
                "nvidia_smi": "ok",
                "node_ready": "true",
                "gpucluster_ready": "false",
                "dra_driver_ready": "false",
                "gpu_devices": "0",
                "mig_listed": "true",
                "mig_devices": "7",
            },
            mig=True,
        )
    with pytest.raises(ClusterError, match="7 MIG devices"):
        bootstrap.validate_report_ok(
            {
                "nvidia_smi": "ok",
                "node_ready": "true",
                "gpucluster_ready": "false",
                "dra_driver_ready": "true",
                "gpu_devices": "0",
                "mig_listed": "true",
                "mig_devices": "1",
            },
            mig=True,
        )
    assert "nvidia.com/mig.config" not in bootstrap.VALIDATE_MIG_SCRIPT
    assert "sleep 10" in bootstrap.VALIDATE_MIG_SCRIPT
    validate = bootstrap.VALIDATE_MIG_SCRIPT
    assert validate.index('"$mig_devices" == "7"') < validate.index("systemctl start lambda-guest-agent.service")
