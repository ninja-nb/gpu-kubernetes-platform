# Provisioning flow

One billed Lambda instance, the host NVIDIA driver left in place, RKE2 plus the GPU Operator over SSH, then Kueue admitting one PyTorch job at a time.

`scripts/deploy.sh` only uses an instance already in Terraform state. `scripts/destroy.sh` still refuses to terminate it.

```mermaid
flowchart TD
  subgraph provision ["1. Provision the instance"]
    preflight["Preflight only: list types, regions, SSH keys"]
    gate{"confirm_paid_instance is true"}
    launch["terraform apply: POST /instance-operations/launch"]
    ready{"status active and public IP present"}
    adopt["Retry adopts the same name and tag instead of launching again"]
    cloudinit["First boot runs provisioning/cloud-init.yaml"]
    agent["Install Lambda guest agent"]
    agentok{"lambda-guest-agent.service is active"}
    preflight --> gate
    gate -->|yes| launch
    gate -->|no| stop["plan and apply stop before create"]
    launch --> ready
    ready -->|yes| cloudinit
    ready -->|no| cleanup["provider terminates the id it just launched"]
    launch -.-> adopt
    cloudinit --> agent --> agentok
  end

  subgraph driver ["2. NVIDIA driver: use the image, do not reinstall"]
    hostdrv["Lambda Ubuntu image already has the NVIDIA driver"]
    smi{"nvidia-smi -L lists a GPU and the driver is 580 or newer"}
    opvalues["GPU Operator values: driver.enabled false, ClusterPolicy off, GPUCluster on"]
    toolkit["Toolkit points containerd at the RKE2 socket"]
    device["ResourceSlice publishes one gpu.nvidia.com device"]
    hostdrv --> smi
    smi -->|yes| opvalues --> toolkit --> device
    smi -->|no| deployfail["scripts/deploy.sh stops"]
  end

  subgraph k8s ["3. Kubernetes on that one node"]
    k3s["Install pinned RKE2 v1.37.3+rke2r1"]
    fw["Drop public TCP 6443. Allow localhost, pods, services, this host"]
    nready{"node Ready, up to 60 tries"}
    helm["Helm install GPU Operator v26.7.3 and wait up to 15m"]
    kube["Write cluster/kubeconfig aimed at 127.0.0.1:6443"]
    tunnel["kubectl only through an SSH tunnel"]
    k3s --> fw --> nready
    nready -->|yes| helm --> kube --> tunnel
    nready -->|no| k3sfail["remote-install.sh exits"]
  end

  subgraph jobs ["4. Queues and jobs"]
    kueue["Helm install Kueue 0.21.0"]
    ctrl{"kueue-controller-manager available"}
    quota["Team A nominal quota: 1 GPU, 8 CPU, 48Gi. Teams B and C borrow only while A is idle"]
    submit["Three Jobs start suspended, each requests nvidia.com/gpu: 1"]
    admit["Kueue admits one workload. The scheduler places that pod on the GPU node"]
    burn["Running job loads GPU, VRAM, CPU, 24Gi RAM, and Ethernet for 180s"]
    charts["Guest agent samples every 5s into the Lambda Cloud console"]
    kueue --> ctrl
    ctrl -->|yes| quota --> submit --> admit --> burn --> charts
  end

  agentok --> hostdrv
  device --> k3s
  tunnel --> validate
  validate{"scripts/validate.sh"}
  validate -->|pass| kueue

  validate -.- v1["nvidia_smi=ok"]
  validate -.- v2["node_ready=true"]
  validate -.- v3["gpucluster ready and one GPU device"]
```

## What each stage is for

| Step | Purpose | What actually proves it |
|---|---|---|
| Preflight CLI | Confirm a 1-GPU type, a region with capacity, and an existing SSH key. No instance is created. | The three `python provisioning/lambda_api.py` commands return data. |
| `confirm_paid_instance` | Stop plan and apply before a billed launch. | Terraform precondition error if it is still false. |
| Launch and poll | One on-demand GPU instance, recorded by id. | Provider waits until status is `active` and a public IP is set. A failed boot terminates that id. |
| cloud-init | Packages, a boot stamp, and the guest agent. It does not install Kubernetes or a container engine. | Last command requires `lambda-guest-agent.service` to be active. Terraform does not wait for that. It only waits for `active` plus an IP. |
| Guest agent | Report GPU utilization, VRAM, host CPU, host memory, and Ethernet to the Lambda Cloud console. This host has no InfiniBand, so that chart stays empty. | `systemctl is-active` during first boot. Nothing in `validate.sh` checks it again. |
| Host NVIDIA driver | The Lambda image already provides `nvidia-smi`. The operator must not replace that driver. The driver must be 580 or newer. | `deploy.sh` runs `nvidia-smi -L` and requires the word `GPU`, then reads the driver version, before RKE2 starts. Below 580 the install stops. Values must keep `driver.enabled: false`. |
| GPU Operator toolkit and DRA driver | Let RKE2 containerd see the existing driver. GPUCluster publishes a ResourceSlice so a pod can request one GPU. The device plugin is not installed. | Helm `--wait` up to 15 minutes, then `validate.sh` requires `gpucluster/gpu-cluster` ready and at least one `gpu.nvidia.com` device. |
| RKE2 | Single server. Traefik and ServiceLB are off. The API stays reachable by pods and is closed to the public internet. | Installer loops until `kubectl get nodes` shows Ready. Firewall unit is enabled. |
| Kubeconfig and tunnel | Laptop kubectl talks to `https://127.0.0.1:6443` through SSH. | Installer rewrites the server address and refuses a kubeconfig that still says `0.0.0.0`. |
| `scripts/validate.sh` | One check after the cluster install, before queues. | `nvidia_smi=ok`, `node_ready=true`, `gpucluster_ready=true`, and `gpu_devices` at least 1. It does not read `node.status.allocatable`. It does not check Kueue or the jobs. |
| Kueue | Team A owns the only GPU. B and C borrow it only when A is idle, so a second GPU job waits instead of being admitted. | Helm `--wait`, then a wait until `kueue-controller-manager` is available. The script then prints workloads and jobs. It does not fail if a job stays suspended. |
| Team jobs | Each job runs for three minutes without sleeping between GPU steps, so the guest-agent samples stay busy. | Admission is Kueue clearing `suspend: true`. Placement is still the Kubernetes scheduler finding the node with a free GPU. Job success is the container log line `done steps=...`. |

## MIG profile

`scripts/up.sh --mig` uses the same launch path, then a different GPU layout. Before RKE2 starts, the host creates seven `1g.5gb` slices. The operator values leave `driver.enabled: false`, leave ClusterPolicy off, and deploy the same GPUCluster. Nothing sets `nvidia.com/mig.config`. `validate.sh --mig` waits until `nvidia-smi -L` lists MIG devices, `gpucluster/gpu-cluster` is ready, and a ResourceSlice lists 7 `mig.nvidia.com` devices.

Kueue then covers `nvidia.com/mig-1g.5gb` with nominal quotas 3, 2, and 2. Each job limit is one slice, 1 CPU, and 4Gi. Team A submits 4 jobs and teams B and C submit 3, so one job per team stays suspended on the slice quota. The container still sizes its extra tensor from `torch.cuda.mem_get_info()`. The plan is [a100-mig.md](a100-mig.md).
