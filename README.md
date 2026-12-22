# GPU Kubernetes Platform

A single-node GPU Kubernetes platform on [Lambda Cloud](https://docs.lambda.com/api/cloud). One command launches one on-demand GPU, installs RKE2 (Rancher Kubernetes Engine 2) and the NVIDIA GPU Operator, and uses Kueue to admit PyTorch jobs from three teams. A retry reuses the instance already in Terraform state.

On one whole GPU, team A holds the nominal quota of 1. Teams B and C borrow it while team A is idle, so one batch job is admitted and the other two stay queued. `scripts/up.sh --mig` uses one A100 40 GB. The host creates seven `1g.5gb` slices and publishes them as `nvidia.com/mig-1g.5gb`. Quotas are 3, 2, and 2, with no borrowing. Team A submits 4 batch jobs and teams B and C submit 3. Seven jobs are admitted and one job in each team stays suspended. Slinky then installs Slurm on the same node. Its worker stays unscheduled until `scripts/demo.sh slurm`.

From Terraform to the queue page.

![From Terraform to the queue page](docs/images/cluster-stack.png)

7 Devices on One A100 40GB GPU, see quota and jobs details.

![7 devices on one A100 40 GB](docs/images/mig-1g.5gb.png)
## Tech stack

| Layer | Choice | What it does |
|---|---|---|
| GPU cloud | Lambda Cloud, one on-demand GPU | Rents one GPU. Billing stops when the instance is terminated. |
| Provisioning | Terraform and a custom Go provider | Starts that GPU, and reuses it instead of starting a second one. |
| Kubernetes | RKE2 (Rancher Kubernetes Engine 2) v1.37.3+rke2r1 | Runs the jobs on that one machine. |
| GPU | NVIDIA GPU Operator v26.7.3, host driver 580 or newer | Installs a GPUCluster and the DRA driver. ClusterPolicy, the device plugin, and the container toolkit stay off. A driver older than 580 stops the install. |
| Scheduling | Kueue 0.21.0, three team queues, one GPU | Gives the GPU to one team at a time. The other two wait. |
| Slurm | Slinky 1.2.3, Slurm 26.05 | Installs a Slurm controller after the team jobs. The worker stays unscheduled until `scripts/demo.sh slurm`. |
| Workload | PyTorch 2.6 CUDA jobs, each requesting one GPU | Training jobs from three teams, each asking for the whole GPU. |

Versions are pinned in `cluster/versions.env` and `slinky/versions.env`. The full list is in [cluster/README.md](cluster/README.md).

## From a live run

Team A, B, C jobs and slurm jobs

![Queue page with Team B running and Team C suspended](docs/images/queue-workload-jobs.png)
![Slurm jobs](docs/images/slurm-job.png)

GPU, VRAM, CPU, and memory while those jobs take turns on the one GPU.

![Lambda metrics while the GPU jobs run](docs/images/gpu-worker-metrics.png)

The instance is one `gpu_1x_a10` in `us-west-2`.

![Lambda instance overview](docs/images/gpu-worker-details.png)



## What it does

The MIG demo is `scripts/demo.sh`. Export `LAMBDA_API_KEY` and `SSH_IDENTITY` first. `bash scripts/demo.sh` prints the order. `up` launches the instance. `batch` and `stopbatch` run and stop the team jobs. `slurm` and `stopslurm` run and stop the Slurm job. `down` is `scripts/stop.sh`. Shutting down the guest does not stop Lambda billing.

1. **Provision.** Terraform launches one on-demand Lambda GPU instance through a small Go provider. There is no official provider for this API. The provider adopts an instance it already owns instead of launching another, and it terminates an instance that never becomes ready.
2. **Install the cluster.** RKE2 and the NVIDIA GPU Operator, pinned. The Lambda driver stays in place. It must be 580 or newer, and an older driver stops the install. The operator creates a GPUCluster and the DRA driver. Readiness is a ResourceSlice. ClusterPolicy, the device plugin, and the container toolkit stay off. The Kubernetes API is reachable only through an SSH tunnel. With `--mig`, the A100 still gets its seven slices before RKE2 starts.
3. **Share the GPU.** Kueue gives three teams a queue. Team A holds the only GPU. Teams B and C borrow it when Team A is idle, so one PyTorch job is admitted at a time and the other two wait. Slinky then installs Slurm on the same node. Its worker stays unscheduled until `scripts/demo.sh slurm`. A page on this machine, forwarded over SSH, shows the Kueue queues and the Slurm queue.

This is a single node. It is not highly available, and it is not a multi-node cluster.

## Status

Provisioning, RKE2, the GPU Operator, Kueue, Slinky, PyTorch jobs, the queue page, and unit tests that never call Lambda.

## Look further

| If you want | Open |
|---|---|
| How to run it | [docs/getting-started.md](docs/getting-started.md) |
| The cluster install and every pinned version | [cluster/README.md](cluster/README.md) |
| How a launch becomes a running job | [docs/provisioning-flow.md](docs/provisioning-flow.md) |
| Why the provider, the quotas, and the single node | [docs/architecture.md](docs/architecture.md) |
| The A100 seven-slice run | [docs/a100-mig.md](docs/a100-mig.md) |
| When a step fails | [docs/troubleshooting.md](docs/troubleshooting.md) |
| Slurm production failures | [docs/slurm-troubleshooting.md](docs/slurm-troubleshooting.md) |
| GPU Operator production failures | [docs/gpu-operator-troubleshooting.md](docs/gpu-operator-troubleshooting.md) |
| The queue and job definitions | `cluster/kueue/` and `cluster/workloads/teams.yaml` |
