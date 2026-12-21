"""Install RKE2 and the GPU Operator on an existing Lambda instance.

Terraform owns launch and terminate. This module only SSHes to an instance
that is already active. kubectl uses an SSH tunnel to 127.0.0.1. The API
listens on the node so pods can reach it, and ports 6443 and 9345 are firewalled
against other sources. Nothing here calls the Lambda API.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Mapping

ROOT = Path(__file__).resolve().parents[1]
CLUSTER = ROOT / "cluster"
RKE2_INSTALL = CLUSTER / "rke2" / "remote-install.sh"
GPU_VALUES = CLUSTER / "gpu-operator" / "values.yaml"
GPU_VALUES_MIG = CLUSTER / "gpu-operator" / "values-mig.yaml"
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
    required = ("RKE2_VERSION", "HELM_VERSION", "GPU_OPERATOR_VERSION")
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


def rke2_config_text() -> str:
    script = RKE2_INSTALL.read_text(encoding="utf-8")
    match = re.search(r"cat >\"\$tmp_config\" <<'EOF'\n(.*?)\nEOF", script, re.DOTALL)
    if match is None:
        raise ClusterError("rke2 config block is missing")
    return match.group(1) + "\n"


def assert_api_is_local(config: str) -> None:
    if "bind-address:" in config:
        raise ClusterError("rke2 bind-address must stay unset so pods can reach the API service")
    if "127.0.0.1" not in config:
        raise ClusterError("rke2 certificate must include 127.0.0.1 for the SSH tunnel")
    script = RKE2_INSTALL.read_text(encoding="utf-8")
    if "--dport 6443" not in script or "--dport 9345" not in script or "-j DROP" not in script:
        raise ClusterError("public access to the Kubernetes API and supervisor ports must be dropped")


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


def driver_major(text: str) -> int:
    line = next((raw.strip() for raw in text.splitlines() if raw.strip()), "")
    match = re.match(r"(\d+)", line)
    if match is None:
        raise ClusterError(f"could not read the NVIDIA driver version: {line or text.strip()}")
    return int(match.group(1))


def log(message: str) -> None:
    print(message, file=sys.stderr, flush=True)


def subprocess_runner(argv: list[str], script: str | None, timeout: float) -> str:
    process = subprocess.Popen(
        argv,
        stdin=subprocess.PIPE if script is not None else None,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    chunks: list[str] = []

    def read_output() -> None:
        assert process.stdout is not None
        for raw in process.stdout:
            text = raw.decode("utf-8", "replace")
            sys.stderr.write(text)
            sys.stderr.flush()
            chunks.append(text)

    reader = threading.Thread(target=read_output)
    reader.start()
    if script is not None and process.stdin is not None:
        process.stdin.write(script.encode("utf-8"))
        process.stdin.close()
    try:
        code = process.wait(timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        process.kill()
        reader.join(timeout=5)
        raise ClusterError(f"timed out after {timeout:.0f}s: {' '.join(argv[:3])}") from exc
    reader.join(timeout=5)
    output = "".join(chunks)
    if code != 0:
        detail = output.strip()
        raise ClusterError(detail or f"command exited {code}")
    return output


def _run(runner: Runner, host: Host, script: str, timeout: float, extra: tuple[str, ...] = ()) -> str:
    return runner([*ssh_argv(host), *extra], script, timeout)


def _step(host: Host, name: str, action: Callable[[], str]) -> str:
    log(f"==> {host.user}@{host.host} {name}")
    started = time.monotonic()
    try:
        result = action()
    except ClusterError:
        log(f"==> {name} failed after {time.monotonic() - started:.0f}s")
        raise
    log(f"==> {name} finished in {time.monotonic() - started:.0f}s")
    return result


def install(
    host: Host,
    runner: Runner,
    kubeconfig_path: Path,
    versions: Mapping[str, str] | None = None,
    mig: bool = False,
) -> str:
    pins = dict(versions or load_versions())
    config = rke2_config_text()
    assert_api_is_local(config)
    values_path = GPU_VALUES_MIG if mig else GPU_VALUES
    values = values_path.read_text(encoding="utf-8")

    def check_gpu() -> str:
        probe = _run(runner, host, "nvidia-smi -L\n", 60)
        if "GPU" not in probe:
            raise ClusterError(f"nvidia-smi did not list a GPU: {probe.strip()}")
        version = _run(
            runner,
            host,
            "nvidia-smi --query-gpu=driver_version --format=csv,noheader\n",
            60,
        )
        major = driver_major(version)
        if major < 580:
            raise ClusterError(
                f"host NVIDIA driver {major} is older than 580; this repo does not replace the Lambda driver"
            )
        return probe

    _step(host, "checking GPU", check_gpu)
    rke2_args = (pins["RKE2_VERSION"], "mig") if mig else (pins["RKE2_VERSION"],)
    _step(
        host,
        f"installing RKE2 {pins['RKE2_VERSION']}",
        lambda: _run(runner, host, RKE2_INSTALL.read_text(encoding="utf-8"), 600, rke2_args),
    )
    _step(host, "uploading GPU Operator values", lambda: _run(runner, host, upload_values_script(values), 30))
    _step(
        host,
        f"installing GPU Operator {pins['GPU_OPERATOR_VERSION']}",
        lambda: _run(
            runner,
            host,
            GPU_INSTALL.read_text(encoding="utf-8"),
            1200,
            (REMOTE_VALUES, pins["HELM_VERSION"], pins["GPU_OPERATOR_VERSION"]),
        ),
    )
    _step(
        host,
        "applying the nvidia.com/gpu DeviceClass",
        lambda: _run(runner, host, DEVICECLASS_GPU_SCRIPT, 60),
    )
    if mig:
        _step(
            host,
            "applying the nvidia.com/mig-1g.5gb DeviceClass",
            lambda: _run(runner, host, DEVICECLASS_MIG_SCRIPT, 60),
        )

    def write_kubeconfig() -> str:
        raw = _run(runner, host, "sudo cat /etc/rancher/rke2/rke2.yaml\n", 30)
        kubeconfig = rewrite_kubeconfig(raw)
        kubeconfig_path.parent.mkdir(parents=True, exist_ok=True)
        kubeconfig_path.write_text(kubeconfig, encoding="utf-8")
        kubeconfig_path.chmod(0o600)
        return kubeconfig

    return _step(host, f"writing kubeconfig {kubeconfig_path}", write_kubeconfig)


def parse_validate_report(report: str, mig: bool = False) -> dict[str, str]:
    fields: dict[str, str] = {}
    for line in report.splitlines():
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        fields[key.strip()] = value.strip()
    required = (
        (
            "nvidia_smi",
            "node_ready",
            "gpucluster_ready",
            "dra_driver_ready",
            "gpu_devices",
            "mig_listed",
            "mig_devices",
        )
        if mig
        else ("nvidia_smi", "node_ready", "gpucluster_ready", "gpu_devices")
    )
    missing = [key for key in required if key not in fields]
    if missing:
        raise ClusterError(f"validate report missing {', '.join(missing)}")
    return fields


def validate_report_ok(fields: Mapping[str, str], mig: bool = False) -> None:
    if fields["nvidia_smi"] != "ok":
        raise ClusterError("nvidia-smi failed")
    if fields["node_ready"] != "true":
        raise ClusterError("rke2 node is not Ready")
    if mig:
        if fields.get("dra_driver_ready") != "true":
            raise ClusterError("NVIDIA DRA driver is not ready")
    elif fields.get("gpucluster_ready") != "true":
        raise ClusterError("GPUCluster gpu-cluster is not ready")
    if mig:
        if fields.get("mig_listed") != "true":
            raise ClusterError("nvidia-smi did not list MIG devices")
        try:
            slices = int(fields["mig_devices"])
        except (KeyError, ValueError) as exc:
            raise ClusterError("mig_devices was not an integer") from exc
        if slices != 7:
            raise ClusterError(f"expected 7 MIG devices, found {slices}")
        return
    try:
        gpus = int(fields["gpu_devices"])
    except (KeyError, ValueError) as exc:
        raise ClusterError("gpu_devices was not an integer") from exc
    if gpus < 1:
        raise ClusterError("published GPU device count is 0")


# device.driver in a DeviceClass selector is the ResourceSlice spec.driver.
# GPU Operator v26 publishes whole GPUs and MIG slices on that same driver.
# A whole GPU has attribute type=gpu. A slice has type=mig and a profile.
# GPUCluster STATUS is the lowercase word ready. notReady does not contain it.
_COUNT_DEVICES_FN = """count_devices() {
  driver="$1"
  want_type="$2"
  want_profile="${3:-}"
  total=0
  while read -r typ profile; do
    if [[ "$typ" != "$want_type" ]]; then
      continue
    fi
    if [[ -n "$want_profile" && "$profile" != "$want_profile" ]]; then
      continue
    fi
    total=$((total + 1))
  done < <(sudo /var/lib/rancher/rke2/bin/kubectl --kubeconfig /etc/rancher/rke2/rke2.yaml get resourceslices.resource.k8s.io -o go-template="{{range .items}}{{if eq .spec.driver \\"$driver\\"}}{{range .spec.devices}}{{with index .attributes \\"type\\"}}{{.string}}{{end}} {{with index .attributes \\"profile\\"}}{{.string}}{{end}}{{println}}{{end}}{{end}}{{end}}" 2>/dev/null || true)
  printf '%s\\n' "$total"
}"""

DEVICECLASS_GPU_SCRIPT = """set -euo pipefail
sudo /var/lib/rancher/rke2/bin/kubectl --kubeconfig /etc/rancher/rke2/rke2.yaml apply -f - <<'EOF'
apiVersion: resource.k8s.io/v1
kind: DeviceClass
metadata:
  name: nvidia-gpu
spec:
  extendedResourceName: nvidia.com/gpu
  selectors:
    - cel:
        expression: device.driver == "gpu.nvidia.com" && device.attributes["gpu.nvidia.com"].type == "gpu"
EOF
"""

# The DRA driver name stays gpu.nvidia.com for slices. The operator's own
# DeviceClass is named mig.nvidia.com and selects type=mig on that driver.
# The profile keeps a 1g.5gb request from matching any other slice shape.
DEVICECLASS_MIG_SCRIPT = """set -euo pipefail
sudo /var/lib/rancher/rke2/bin/kubectl --kubeconfig /etc/rancher/rke2/rke2.yaml apply -f - <<'EOF'
apiVersion: resource.k8s.io/v1
kind: DeviceClass
metadata:
  name: nvidia-mig-1g-5gb
spec:
  extendedResourceName: nvidia.com/mig-1g.5gb
  selectors:
    - cel:
        expression: device.driver == "gpu.nvidia.com" && device.attributes["gpu.nvidia.com"].type == "mig" && device.attributes["gpu.nvidia.com"].profile == "1g.5gb"
EOF
"""

VALIDATE_SCRIPT = (
    """set -euo pipefail
if nvidia-smi -L >/dev/null; then
  echo "nvidia_smi=ok"
else
  echo "nvidia_smi=failed"
  exit 1
fi
if sudo /var/lib/rancher/rke2/bin/kubectl --kubeconfig /etc/rancher/rke2/rke2.yaml get nodes --no-headers | grep -q ' Ready'; then
  echo "node_ready=true"
else
  echo "node_ready=false"
  exit 1
fi
# DRA devices are not published on the node status resource list.
"""
    + _COUNT_DEVICES_FN
    + """
gpus=0
gpucluster_ready=false
for attempt in $(seq 1 18); do
  if sudo /var/lib/rancher/rke2/bin/kubectl --kubeconfig /etc/rancher/rke2/rke2.yaml get gpucluster gpu-cluster --no-headers 2>/dev/null | grep -q ready; then
    gpucluster_ready=true
  else
    gpucluster_ready=false
  fi
  gpus="$(count_devices gpu.nvidia.com gpu)"
  gpus="${gpus:-0}"
  echo "gpu_check gpucluster_ready=${gpucluster_ready} gpu_devices=${gpus} attempt=${attempt}"
  if [[ "$gpucluster_ready" == true && "$gpus" =~ ^[0-9]+$ && "$gpus" -ge 1 ]]; then
    break
  fi
  sleep 10
done
echo "gpucluster_ready=${gpucluster_ready}"
echo "gpu_devices=${gpus:-0}"
"""
)

VALIDATE_MIG_SCRIPT = (
    """set -euo pipefail
if sudo /var/lib/rancher/rke2/bin/kubectl --kubeconfig /etc/rancher/rke2/rke2.yaml get nodes --no-headers | grep -q ' Ready'; then
  echo "node_ready=true"
else
  echo "node_ready=false"
  exit 1
fi
"""
    + _COUNT_DEVICES_FN
    + """
gpus=0
mig_devices=0
gpucluster_ready=false
dra_driver_ready=false
listed=false
smi=""
for attempt in $(seq 1 18); do
  smi="$(nvidia-smi -L 2>/dev/null || true)"
  if [[ "$smi" == *GPU* && "$smi" == *MIG* ]]; then
    listed=true
  else
    listed=false
  fi
  # GPU Operator v26.7 keeps gpu-cluster notReady on an all-MIG node: its
  # validator claims a type=gpu device, and a fully partitioned A100 has none.
  # The DRA kubelet plugin is the operand that publishes the slices.
  if sudo /var/lib/rancher/rke2/bin/kubectl --kubeconfig /etc/rancher/rke2/rke2.yaml get gpucluster gpu-cluster --no-headers 2>/dev/null | grep -q ready; then
    gpucluster_ready=true
  else
    gpucluster_ready=false
  fi
  driver_counts="$(sudo /var/lib/rancher/rke2/bin/kubectl --kubeconfig /etc/rancher/rke2/rke2.yaml -n gpu-operator get daemonset nvidia-dra-driver-kubelet-plugin -o go-template='{{.status.numberReady}} {{.status.desiredNumberScheduled}}' 2>/dev/null || true)"
  if [[ "$driver_counts" == "1 1" ]]; then
    dra_driver_ready=true
  else
    dra_driver_ready=false
  fi
  gpus="$(count_devices gpu.nvidia.com gpu)"
  mig_devices="$(count_devices gpu.nvidia.com mig 1g.5gb)"
  gpus="${gpus:-0}"
  mig_devices="${mig_devices:-0}"
  echo "mig_check listed=${listed} gpucluster_ready=${gpucluster_ready} dra_driver_ready=${dra_driver_ready} gpu_devices=${gpus} mig_devices=${mig_devices} attempt=${attempt}"
  if [[ "$listed" == true && "$dra_driver_ready" == true && "$mig_devices" == "7" ]]; then
    break
  fi
  sleep 10
done
# The mode change is finished. The guest agent can hold the card again.
if [[ "$listed" == true && "$dra_driver_ready" == true && "$mig_devices" == "7" ]]; then
  if systemctl cat lambda-guest-agent.service >/dev/null 2>&1; then
    sudo systemctl start lambda-guest-agent.service
  fi
fi
if [[ "$smi" == *GPU* ]]; then
  echo "nvidia_smi=ok"
else
  echo "nvidia_smi=failed"
fi
if [[ "$listed" == true ]]; then
  echo "mig_listed=true"
else
  echo "mig_listed=false"
fi
echo "gpucluster_ready=${gpucluster_ready}"
echo "dra_driver_ready=${dra_driver_ready}"
echo "gpu_devices=${gpus:-0}"
echo "mig_devices=${mig_devices:-0}"
"""
)


def validate(host: Host, runner: Runner, mig: bool = False) -> dict[str, str]:
    script = VALIDATE_MIG_SCRIPT if mig else VALIDATE_SCRIPT
    report = _run(runner, host, script, 720 if mig else 240)
    fields = parse_validate_report(report, mig=mig)
    validate_report_ok(fields, mig=mig)
    return fields


def status_text(host: Host, runner: Runner) -> str:
    remote = "nvidia-smi -L; if command -v rke2 >/dev/null 2>&1; then sudo /var/lib/rancher/rke2/bin/kubectl --kubeconfig /etc/rancher/rke2/rke2.yaml get nodes; else echo 'rke2=not-installed'; fi\n"
    return _run(runner, host, remote, 60)


def _host_from_args(args: argparse.Namespace) -> Host:
    identity = Path(args.identity).expanduser()
    if not identity.is_file():
        raise ClusterError(f"SSH identity is not a file: {identity}")
    return Host(host=args.host, user=args.user, identity=str(identity))


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--host", required=True)
    common.add_argument("--user", default="ubuntu")
    common.add_argument("--identity", required=True)
    parser = argparse.ArgumentParser(description="Install RKE2 and the GPU Operator over SSH. Does not launch instances.")
    sub = parser.add_subparsers(dest="command", required=True)
    install_parser = sub.add_parser(
        "install",
        parents=[common],
        help="Install RKE2 and the GPU Operator on an existing instance",
    )
    install_parser.add_argument("--kubeconfig", default=str(DEFAULT_KUBECONFIG))
    install_parser.add_argument("--mig", action="store_true", help="Partition one A100 40 GB into seven 1g.5gb slices")
    sub.add_parser("status", parents=[common], help="Show the GPU and the RKE2 node")
    validate_parser = sub.add_parser(
        "validate",
        parents=[common],
        help="Require nvidia-smi, a Ready node, a ready GPUCluster, and a published GPU device",
    )
    validate_parser.add_argument("--mig", action="store_true", help="Require seven 1g.5gb MIG slices")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        host = _host_from_args(args)
        if args.command == "install":
            path = Path(args.kubeconfig)
            install(host, subprocess_runner, path, mig=args.mig)
            print(f"kubeconfig={path}")
            print(f"api={API_SERVER}")
            print(
                "tunnel: ssh -i "
                f"{host.identity} -L 6443:127.0.0.1:6443 {host.user}@{host.host}"
            )
        elif args.command == "status":
            log(f"==> {host.user}@{host.host} reading GPU and node status")
            sys.stdout.write(status_text(host, subprocess_runner))
        elif args.command == "validate":
            log(f"==> {host.user}@{host.host} validating cluster")
            fields = validate(host, subprocess_runner, mig=args.mig)
            if args.mig:
                print(
                    f"nvidia_smi={fields['nvidia_smi']} node_ready={fields['node_ready']} "
                    f"gpucluster_ready={fields['gpucluster_ready']} gpu_devices={fields['gpu_devices']} "
                    f"mig_listed={fields['mig_listed']} mig_devices={fields['mig_devices']}"
                )
            else:
                print(
                    f"nvidia_smi={fields['nvidia_smi']} node_ready={fields['node_ready']} "
                    f"gpucluster_ready={fields['gpucluster_ready']} gpu_devices={fields['gpu_devices']}"
                )
        else:
            parser.error(f"unknown command {args.command}")
    except ClusterError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
