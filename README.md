# GPU Kubernetes Platform

A single-node GPU Kubernetes platform on [Lambda Cloud](https://docs.lambda.com/api/cloud). It provisions a GPU, installs Kubernetes and the NVIDIA stack, and schedules PyTorch jobs for several teams against one shared GPU.

Teams contend for scarce GPUs. Launching the machine is the small part. The useful part is launching it once (a retry must not start a second billed GPU), exposing that GPU to Kubernetes, and deciding which team's job runs when only one GPU is free.

From Terraform to one running job.

![From Terraform to one running job](docs/images/from-terraform-to-one-job.png)

One GPU, one team at a time. Team A is admitted. Teams B and C stay queued.

![One GPU, one team at a time](docs/images/one-gpu-one-team.png)

## Tech stack

| Layer | Choice | What it does |
|---|---|---|
| GPU cloud | Lambda Cloud, one on-demand GPU | Rents one GPU. Billing stops when the instance is terminated. |
| Provisioning | Terraform and a custom Go provider | Starts that GPU, and reuses it instead of starting a second one. |
| Kubernetes | RKE2 v1.37.3+rke2r1 | Runs the jobs on that one machine. |
| GPU | NVIDIA GPU Operator v26.7.3, host driver 580 or newer | Installs a GPUCluster and the DRA driver. The device plugin is not used. A driver older than 580 stops the install. |
| Scheduling | Kueue 0.21.0, three team queues, one GPU | Gives the GPU to one team at a time. The other two wait. |
| Workload | PyTorch 2.6 CUDA jobs, each requesting one GPU | Training jobs from three teams, each asking for the whole GPU. |

Versions are pinned in `cluster/versions.env`.

## From a live run

Team A has finished. Team B is running. Team C stays suspended.

![Queue page with Team B running and Team C suspended](docs/images/queue-workload-jobs.png)

GPU, VRAM, CPU, and memory while those jobs take turns on the one GPU.

![Lambda metrics while the GPU jobs run](docs/images/gpu-worker-metrics.png)

The instance is one `gpu_1x_a10` in `us-west-1`.

![Lambda instance overview](docs/images/gpu-worker-details.png)

## What it does

One command, `scripts/up.sh`, does the following. `scripts/stop.sh` terminates the instance. Shutting down the guest does not stop Lambda billing.

1. **Provision.** Terraform launches one on-demand Lambda GPU instance through a small Go provider. There is no official provider for this API. The provider adopts an instance it already owns instead of launching another, and it terminates an instance that never becomes ready.
2. **Install the cluster.** RKE2 and the NVIDIA GPU Operator, pinned. The Lambda driver stays in place. It must be 580 or newer, and an older driver stops the install. The operator creates a GPUCluster and the DRA driver. Readiness is a ResourceSlice. The device plugin path is gone. The Kubernetes API is reachable only through an SSH tunnel. With `--mig`, the A100 still gets its seven slices before RKE2 starts.
3. **Share the GPU.** Kueue gives three teams a queue. Team A holds the only GPU. Teams B and C borrow it when Team A is idle, so one PyTorch job is admitted at a time and the other two wait. A page on this machine, forwarded over SSH, shows that admission as it changes.

This is a single node. It is not highly available, and it is not a multi-node cluster.

## Status

Provisioning, RKE2, the GPU Operator, Kueue, PyTorch jobs, the queue page, and unit tests that never call Lambda.

## Look further

| If you want | Open |
|---|---|
| How to run it | [docs/getting-started.md](docs/getting-started.md) |
| How a launch becomes a running job | [docs/provisioning-flow.md](docs/provisioning-flow.md) |
| Why the provider, the quotas, and the single node | [docs/architecture.md](docs/architecture.md) |
| The queue and job definitions | `cluster/kueue/` and `cluster/workloads/teams.yaml` |
