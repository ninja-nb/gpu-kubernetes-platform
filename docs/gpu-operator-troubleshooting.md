# GPU Operator troubleshooting

Production bottlenecks and failure modes for the NVIDIA GPU Operator on a Kubernetes GPU cluster. This repo leaves the Lambda driver in place. ClusterPolicy, the device plugin, and the container toolkit stay off. Checks for that install are in [troubleshooting.md](troubleshooting.md).

![NVIDIA GPU Operator production challenges](images/gpu-issues.jpg)

Four groups feed the GPU Operator control plane (ClusterPolicy and the dependency chain): driver and kernel lifecycle, runtime and scheduling, scale and upgrade disruptions, and MIG and telemetry. Useful checks are `kubectl get pods -n gpu-operator`, `kubectl describe node`, the validator logs, and `dcgm-exporter`.

![NVIDIA GPU Operator dependency chain](images/gpu-operator-error-steps.jpg)

Walk the chain in order. A later pod stays in `Init` because an earlier operand failed. The triage command is `kubectl get pods -n gpu-operator -l app.kubernetes.io/part-of=gpu-operator`.

1. **NFD.** The node has PCI GPU labels, including `feature.node.kubernetes.io/pci-10de.present=true`. If not, check the `nfd-worker` DaemonSet, node taints, and that the NFD version matches the cluster.
2. **Driver DaemonSet.** `nvidia-smi` runs inside the driver container. If not, blacklist `nouveau`, match kernel headers, check the registry pull secret, and check `dmesg`.
3. **Container toolkit.** containerd or CRI-O has the NVIDIA runtime, and the CDI spec is injected. If not, inspect `/etc/containerd/config.toml`, the toolkit container logs, and restart the runtime.
4. **Device plugin.** The node reports allocatable `nvidia.com/gpu` greater than 0. If not, read the device-plugin logs, confirm single versus mixed MIG, and inspect the kubelet socket.
5. **GFD.** Detailed `nvidia.com/gpu.*` labels are on the node. If not, read the gpu-feature-discovery logs, check that it can reach NFD, and inspect ClusterPolicy.
6. **Validator.** All four init containers (driver, toolkit, plugin, CUDA) pass. If not, read the validator pod logs, run a small CUDA workload, and inspect `driver-validation`.

| Category | Specific Issue | Root Cause | Common Symptoms | Production Mitigation |
|---|---|---|---|---|
| Driver & Kernel Lifecycle | Driver Pod CrashLoops & Compilation Failures | Host kernel upgrades without matching precompiled driver containers, or the `nouveau` open-source driver remaining loaded on the host. | `nvidia-driver-daemonset` stuck in `CrashLoopBackOff` or `ImagePullBackOff`; downstream pods stuck in `Init:0/1`. | Blacklist `nouveau` in host OS images; pin OS kernel versions; mirror precompiled driver images in a local registry. |
| Dependency Chain | Cascading Operand Init Stalls | Strict startup dependency chain (NFD, then driver, toolkit, device plugin, GFD, and validator) where one failure blocks every later component. | `nvidia-operator-validator` stuck in `Init:0/4`; nodes report 0 allocatable `nvidia.com/gpu` resources. | Triage top-down from `nvidia-driver-daemonset` and `nvidia-container-toolkit` logs rather than debugging the validator. |
| Container Runtime | Runtime Sandbox & CDI Mismatches | `nvidia-container-toolkit` failing to inject the NVIDIA runtime handler into containerd or CRI-O, or CDI spec conflicts. | `FailedCreatePodSandBox`: no runtime for `nvidia` is configured when scheduling GPU workloads. | Verify `/etc/containerd/config.toml` runtime registration; standardize on CDI (`cdi.enabled=true`) across modern clusters. |
| Operator Scaling | Operator Controller OOMKills at Scale | Default memory limits on the main `gpu-operator` controller deployment are too small for clusters with 300 or more nodes. | `gpu-operator` pod repeatedly OOMKills and restarts during node rollouts or cluster-wide reconciliations. | Increase `gpu-operator` deployment memory requests and limits (for example a 600Mi request and a 1400Mi limit) in ClusterPolicy or Helm values. |
| Upgrades & Disruptions | Uncontrolled Driver Upgrade Evictions | Enabling `driver.upgradePolicy.autoUpgrade=true` without PodDisruptionBudgets or a maintenance window. | Rolling driver upgrades cordon and drain active multi-node training jobs at the same time, breaking distributed runs. | Set `autoUpgrade: false` for production training pools, or configure `maxParallelUpgrades` and strict drain timeouts. |
| GPU Partitioning (MIG) | MIG Strategy & Resource Name Mismatches | Switching between single and mixed MIG strategies, or failing to release active GPU handles before reconfiguring MIG. | `nvidia-mig-manager` fails with `Device or resource busy`; pods stay Pending requesting `nvidia.com/gpu` instead of `nvidia.com/mig-*`. | Drain workload pods and pause DCGM and the device plugin before applying `nvidia.com` labels; align pod specs with mixed versus single resource names. |
| Telemetry & Health | DCGM Exporter CPU Spikes & NVLink Watch Failures | High-frequency scraping of dense NVLink and profiling counters on large multi-GPU hosts (for example H100 or B200), or unsupported field IDs. | `nvidia-dcgm-exporter` pins a CPU core at 100% or crashloops, so Prometheus and Grafana GPU alerts go blind. | Curate custom `dcgm-metrics.csv` profiles to disable unsupported or heavy NVLink counters; tune Prometheus scrape intervals. |
| Scheduling & Taints | Missing Tolerations & Node Feature Drift | Dedicated GPU nodes tainted `NoSchedule` (for example `nvidia.com/gpu`), or NFD failing to label nodes. | Operator DaemonSets show 0 desired pods on tainted GPU nodes; `nodeSelector` jobs remain unschedulable. | Configure `daemonsets.tolerations` in ClusterPolicy to match GPU node taints; verify `node-feature-discovery` worker pods are healthy. |
