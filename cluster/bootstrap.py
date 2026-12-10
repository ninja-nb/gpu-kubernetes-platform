"""Install K3s and the GPU Operator on an existing Lambda instance.

Terraform owns launch and terminate. This module only SSHes to an instance
that is already active. The Kubernetes API binds to 127.0.0.1. kubectl uses
an SSH tunnel. Nothing here calls the Lambda API.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Mapping

ROOT = Path(__file__).resolve().parents[1]
CLUSTER = ROOT / "cluster"
K3S_INSTALL = CLUSTER / "k3s" / "remote-install.sh"
GPU_VALUES = CLUSTER / "gpu-operator" / "values.yaml"
GPU_INSTALL = CLUSTER / "gpu-operator" / "remote-install.sh"
VERSIONS = CLUSTER / "versions.env"
DEFAULT_KUBECONFIG = CLUSTER / "kubeconfig"
API_SERVER = "https://127.0.0.1:6443"
REMOTE_VALUES = "/tmp/gpu-operator-values.yaml"

Runner = Callable[[list[str], str | None, float], str]


class ClusterError(Exception):
    pass


@dataclass(frozen=True)
class Host:
    host: str
    user: str
    identity: str


def load_versions(path: Path = VERSIONS) -> dict[str, str]:
    values: dict[str, str] = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip()
    required = ("K3S_VERSION", "HELM_VERSION", "GPU_OPERATOR_VERSION")
    missing = [key for key in required if not values.get(key)]
    if missing:
        raise ClusterError(f"missing version pins: {', '.join(missing)}")
    return values


def ssh_argv(host: Host) -> list[str]:
    if not host.host or not host.user or not host.identity:
        raise ClusterError("host, user, and identity are required")
    return [
        "ssh",
        "-i",
        host.identity,
        "-o",
        "BatchMode=yes",
        "-o",
        "StrictHostKeyChecking=accept-new",
        "-o",
        "IdentitiesOnly=yes",
        "-o",
        "ConnectTimeout=20",
        f"{host.user}@{host.host}",
        "bash",
        "-s",
        "--",
    ]


def k3s_config_text() -> str:
    script = K3S_INSTALL.read_text(encoding="utf-8")
    match = re.search(r"cat >\"\$tmp_config\" <<'EOF'\n(.*?)\nEOF", script, re.DOTALL)
    if match is None:
        raise ClusterError("k3s config block is missing")
    return match.group(1) + "\n"


def assert_api_is_local(config: str) -> None:
    if 'bind-address: "127.0.0.1"' not in config:
        raise ClusterError("k3s must bind the API to 127.0.0.1")
    if "0.0.0.0" in config:
        raise ClusterError("k3s config must not bind the API on all interfaces")


def rewrite_kubeconfig(raw: str, server: str = API_SERVER) -> str:
    if not raw.strip():
        raise ClusterError("kubeconfig was empty")
    rewritten, count = re.subn(
        r"(?m)^(\s*server:\s*)\S+",
        rf"\g<1>{server}",
        raw,
        count=1,
    )
    if count != 1:
        raise ClusterError("kubeconfig has no server address")
    if "0.0.0.0" in rewritten:
        raise ClusterError("kubeconfig still references 0.0.0.0")
    return rewritten


def upload_values_script(content: str) -> str:
    if "GPU_OPERATOR_VALUES" in content:
        raise ClusterError("values file collides with the upload delimiter")
    if re.search(r"(?m)^driver:\n(?:  .*\n)*  enabled:\s*true\s*$", content) or re.search(
        r"(?m)^driver:\n  enabled:\s*false\s*$", content
    ) is None:
        raise ClusterError("GPU Operator values must set driver.enabled to false")
    return (
        "cat > /tmp/gpu-operator-values.yaml <<'GPU_OPERATOR_VALUES'\n"
        f"{content.rstrip()}\n"
        "GPU_OPERATOR_VALUES\n"
        "chmod 644 /tmp/gpu-operator-values.yaml\n"
    )


def subprocess_runner(argv: list[str], script: str | None, timeout: float) -> str:
    try:
        completed = subprocess.run(
            argv,
            input=None if script is None else script.encode("utf-8"),
            capture_output=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise ClusterError(f"timed out after {timeout:.0f}s: {' '.join(argv[:3])}") from exc
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout).decode("utf-8", "replace").strip()
        raise ClusterError(detail or f"command exited {completed.returncode}")
    return completed.stdout.decode("utf-8", "replace")


def _run(runner: Runner, host: Host, script: str, timeout: float, extra: tuple[str, ...] = ()) -> str:
    return runner([*ssh_argv(host), *extra], script, timeout)


def install(host: Host, runner: Runner, kubeconfig_path: Path, versions: Mapping[str, str] | None = None) -> str:
    pins = dict(versions or load_versions())
    config = k3s_config_text()
    assert_api_is_local(config)
    values = GPU_VALUES.read_text(encoding="utf-8")
    probe = _run(runner, host, "nvidia-smi -L\n", 60)
    if "GPU" not in probe:
        raise ClusterError("nvidia-smi did not list a GPU")
    _run(runner, host, K3S_INSTALL.read_text(encoding="utf-8"), 600, (pins["K3S_VERSION"],))
    _run(runner, host, upload_values_script(values), 30)
    _run(
        runner,
        host,
        GPU_INSTALL.read_text(encoding="utf-8"),
        1200,
        (REMOTE_VALUES, pins["HELM_VERSION"], pins["GPU_OPERATOR_VERSION"]),
    )
    raw = _run(runner, host, "sudo cat /etc/rancher/k3s/k3s.yaml\n", 30)
    kubeconfig = rewrite_kubeconfig(raw)
    kubeconfig_path.parent.mkdir(parents=True, exist_ok=True)
    kubeconfig_path.write_text(kubeconfig, encoding="utf-8")
    kubeconfig_path.chmod(0o600)
    return kubeconfig


def parse_validate_report(report: str) -> dict[str, str]:
    fields: dict[str, str] = {}
    for line in report.splitlines():
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        fields[key.strip()] = value.strip()
    required = ("nvidia_smi", "node_ready", "gpu_allocatable")
    missing = [key for key in required if key not in fields]
    if missing:
        raise ClusterError(f"validate report missing {', '.join(missing)}")
    return fields


def validate_report_ok(fields: Mapping[str, str]) -> None:
    if fields["nvidia_smi"] != "ok":
        raise ClusterError("nvidia-smi failed")
    if fields["node_ready"] != "true":
        raise ClusterError("k3s node is not Ready")
    try:
        gpus = int(fields["gpu_allocatable"])
    except ValueError as exc:
        raise ClusterError("gpu_allocatable was not an integer") from exc
    if gpus < 1:
        raise ClusterError("node has no allocatable nvidia.com/gpu")


VALIDATE_SCRIPT = """set -euo pipefail
if nvidia-smi -L >/dev/null; then
  echo "nvidia_smi=ok"
else
  echo "nvidia_smi=failed"
  exit 1
fi
if sudo k3s kubectl get nodes --no-headers | grep -q ' Ready'; then
  echo "node_ready=true"
else
  echo "node_ready=false"
  exit 1
fi
gpus="$(sudo k3s kubectl get nodes -o jsonpath='{.items[0].status.allocatable.nvidia\\.com/gpu}')"
echo "gpu_allocatable=${gpus:-0}"
"""


def validate(host: Host, runner: Runner) -> dict[str, str]:
    report = _run(runner, host, VALIDATE_SCRIPT, 120)
    fields = parse_validate_report(report)
    validate_report_ok(fields)
    return fields


def status_text(host: Host, runner: Runner) -> str:
    remote = "nvidia-smi -L; if command -v k3s >/dev/null 2>&1; then sudo k3s kubectl get nodes; else echo 'k3s=not-installed'; fi\n"
    return _run(runner, host, remote, 60)


def _host_from_args(args: argparse.Namespace) -> Host:
    identity = Path(args.identity).expanduser()
    if not identity.is_file():
        raise ClusterError(f"SSH identity is not a file: {identity}")
    return Host(host=args.host, user=args.user, identity=str(identity))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Install K3s and the GPU Operator over SSH. Does not launch instances.")
    parser.add_argument("--host", required=True)
    parser.add_argument("--user", default="ubuntu")
    parser.add_argument("--identity", required=True)
    sub = parser.add_subparsers(dest="command", required=True)
    install_parser = sub.add_parser("install", help="Install K3s and the GPU Operator on an existing instance")
    install_parser.add_argument("--kubeconfig", default=str(DEFAULT_KUBECONFIG))
    sub.add_parser("status", help="Show the GPU and the K3s node")
    sub.add_parser("validate", help="Require nvidia-smi, a Ready node, and nvidia.com/gpu")
    args = parser.parse_args(argv)
    try:
        host = _host_from_args(args)
        if args.command == "install":
            path = Path(args.kubeconfig)
            install(host, subprocess_runner, path)
            print(f"kubeconfig={path}")
            print(f"api={API_SERVER}")
            print(
                "tunnel: ssh -i "
                f"{host.identity} -L 6443:127.0.0.1:6443 {host.user}@{host.host}"
            )
        elif args.command == "status":
            sys.stdout.write(status_text(host, subprocess_runner))
        elif args.command == "validate":
            fields = validate(host, subprocess_runner)
            print(
                f"nvidia_smi={fields['nvidia_smi']} node_ready={fields['node_ready']} "
                f"gpu_allocatable={fields['gpu_allocatable']}"
            )
        else:
            parser.error(f"unknown command {args.command}")
    except ClusterError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
