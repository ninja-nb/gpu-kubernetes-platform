# A100 MIG proof of concept

Today one physical GPU is one Kubernetes device (`nvidia.com/gpu: 1`). Kueue gives that device to team A and lets B and C borrow it only while A is idle, so one PyTorch job runs and the other two wait. This proof of concept keeps that path. A separate install profile partitions one A100 40 GB into seven hardware slices, admits 3, 2, and 2 jobs, and leaves one job per team suspended.

Use a 1× A100 40 GB. That is the cheapest Lambda instance that can do MIG, at about $1.99 per GPU-hour for either the SXM or the PCIe type. One card splits into as many as seven slices, which is enough to show several jobs sharing a GPU.

Skip the 2× H100. That machine is about $4.79 per GPU-hour, so roughly $9.58 an hour, and a second card does not teach you anything the first card does not. MIG is per card.

A 1× GH200 is the other small option, about $2.59 an hour. Lambda’s own MIG tutorial is written for that type. It costs more than the A100 and still has only one GPU, and its slice names differ from the A100 40 GB profile used here.

Launch only after `instance-types` shows capacity, and terminate the instance when you are done looking. The current PyTorch job sizes itself to whatever memory the slice reports, so it can run on a small A100 slice.

```mermaid
flowchart TD
  preflight["instance-types: 1x A100 40GB with capacity"]
  launch["terraform apply: one instance"]
  slices["host creates seven 1g.5gb slices before RKE2"]
  rke2["RKE2 plus GPUCluster, host driver left in place"]
  advertise["ResourceSlice lists 7 1g.5gb slices"]
  queues["Kueue quotas 3 plus 2 plus 2 slices"]
  jobs["10 jobs: 7 admitted, one waiter per team"]
  slinky["Slinky worker stays unscheduled until demo.sh slurm"]
  stop["stop.sh terminates the instance"]
  preflight --> launch --> slices --> rke2 --> advertise --> queues --> jobs --> slinky --> stop
```

## What changes

The sharing model changes from taking turns on one device to owning slices of one card.

- The host driver stays (`driver.enabled: false`). It must be 580 or newer. An older driver stops the install, and this repo does not replace the Lambda driver. Before RKE2 starts, the host enables MIG and creates seven `1g.5gb` instances. That profile is the A100 40 GB one. `1g.10gb` is the 80 GB / H100 profile and will not apply here. The GPU Operator deploys a GPUCluster and the DRA driver. ClusterPolicy stays off, so the device plugin, the container toolkit, the MIG manager, and `mig.strategy` stay off, and nothing labels the node `nvidia.com/mig.config`. DCGM Exporter stays off.
- The device plugin path is gone. A ResourceSlice lists the seven slices as `gpu.nvidia.com` devices with `type=mig` and `profile=1g.5gb`. A DeviceClass sets `extendedResourceName` to `nvidia.com/mig-1g.5gb` and selects that driver, type, and profile. Each slice has its own memory and compute, and the pods run together. GPU Operator v26.7 keeps `gpu-cluster` `notReady` here: its validator claims a `type=gpu` device, and a fully partitioned A100 does not publish one. Readiness is the DRA kubelet plugin plus those seven slices.
- Kueue’s covered resource becomes `nvidia.com/mig-1g.5gb`. Nominal quota is the whole card: team A 3, team B 2, team C 2. Each of those resources sets `borrowingLimit: 0`. An empty limit would let a queue borrow unused slices from the other teams. Each team also gets its own 8 CPU and 40Gi, so the seven admitted pods are not stuck on the old shared 8 CPU and 48Gi.
- Each job’s request and limit change from `nvidia.com/gpu: 1` to `nvidia.com/mig-1g.5gb: 1`. Kueue charges the request. The MIG copies also request 1 CPU and 4Gi, and they allocate 1Gi of host RAM, so seven admitted pods fit on the instance. The script still sizes the extra tensor from `torch.cuda.mem_get_info()`, so a ~5 GB slice is enough. The two fixed 8192×8192 matrices are about 256 MiB each and fit before that hold.
- Submission is one job past each share: team A gets `train-1` through `train-4`, and teams B and C get `train-1` through `train-3`. Kueue admits 3, 2, and 2. The last job in each namespace stays suspended. CPU and memory quota still cover that extra job, so it is waiting on the slice count.
- [scripts/validate.sh](../scripts/validate.sh) waits until `nvidia-smi -L` lists MIG devices, the DRA kubelet plugin is ready, and a ResourceSlice lists 7 `gpu.nvidia.com` devices with `type=mig` and `profile=1g.5gb`. It does not read `node.status.allocatable`.

The queue page already prints queues, workloads, jobs, and the Slurm queue. It shows 3, 2, and 2 admitted workloads, plus one pending workload in each queue. The Slurm worker stays unscheduled until `bash scripts/demo.sh slurm`. The Lambda guest-agent charts still show one physical GPU. The proof is the seven running pods and a `vram_total` of about 5 GB in each log, not seven GPUs in the Lambda console. DCGM Exporter stays off, and `gpu-cluster` stays `notReady`.

## How a run works

1. `instance-types` is filtered to rows with `gpus: 1`, an A100 40 GB `gpu_description` (SXM or PCIe), a non-empty `regions_with_capacity_available`, and enough host (at least 26 vCPUs and 160 GiB) for the seven admitted pods. H100, GH200, A10, 80 GB, and any multi-GPU row are dropped. If both A100 shapes have capacity, either is fine; pick the cheaper one. If none have capacity, stop. Nothing is launched.
2. `terraform.tfvars` is set to that `name` and one region from that row. `bash scripts/demo.sh capacity` lists a usable row, and `bash scripts/demo.sh up` runs `scripts/up.sh --yes --mig`. That script lists types again and exits before the first apply if that type no longer has capacity in that region. A later run reuses the instance already in Terraform state and does not require the type to still show free capacity. Launch and terminate stay in the Go provider. No provider change. Export `LAMBDA_API_KEY` and `SSH_IDENTITY` before `demo.sh`.
3. Install partitions the A100 into seven `1g.5gb` slices before RKE2 starts. The guest agent, `nvidia-persistenced`, and any Kubernetes process are stopped first, because the driver will not reset the GPU while a client has it open. Persistence mode is turned back on only after the seven slices exist, and only then does RKE2 start. Helm uses the MIG values and deploys a GPUCluster. A DeviceClass maps the `1g.5gb` slices to `nvidia.com/mig-1g.5gb`. The guest agent is started again only after seven of those slices are published. Jobs start after that.
4. Kueue admits 3 jobs for team A, 2 for team B, and 2 for team C. The scheduler places those seven pods on the seven devices. `train-4` in team A and `train-3` in teams B and C stay suspended. Admitted counts are the share. The suspended job is past that share.
5. Slinky installs after the team jobs. The Slurm worker asks for every `1g.5gb` slice and stays unscheduled until `bash scripts/demo.sh slurm`.
6. On the queue page, admitted workloads are 3, 2, and 2, and each queue has one pending workload. `bash scripts/demo.sh batch` runs the team jobs. `stopbatch` stops them. `slurm` runs one Slurm job. `stopslurm` stops that worker. `bash scripts/demo.sh down` terminates the instance. Shutdown inside the guest does not stop billing. A short look is about $1.99 for the hour.

## What stays

The custom provider, adopt-on-retry, `confirm_paid_instance`, cloud-init, the SSH-only API, Kueue 0.21.0, Slinky 1.2.3, and the PyTorch image stay. Default `scripts/up.sh` (no `--mig`) still installs the current whole-GPU time-share layout for a cheap 1-GPU type such as `gpu_1x_a10`. An A10 cannot do MIG, so this profile must not become the default values file.

## Files

- [provisioning/lambda_api.py](../provisioning/lambda_api.py): filter for a usable 1× A100 40 GB row, and a CLI check `up.sh --mig` can run before apply.
- [cluster/gpu-operator/values-mig.yaml](../cluster/gpu-operator/values-mig.yaml): the MIG values file. `driver.enabled` is false, `clusterPolicy.deployCR` is false, `gpuCluster.deployCR` is true, and `dcgmExporter.enabled` is false. The container toolkit stays off with ClusterPolicy.
- [cluster/bootstrap.py](../cluster/bootstrap.py): refuse a driver older than 580, apply the MIG DeviceClass after Helm, and validate seven `1g.5gb` ResourceSlice devices. The install does not set `nvidia.com/mig.config`.
- [cluster/kueue/quotas.yaml](../cluster/kueue/quotas.yaml): a sibling MIG quota file (3 / 2 / 2 slices, per-team CPU and memory, no borrowing).
- [cluster/workloads/teams.yaml](../cluster/workloads/teams.yaml): at MIG install time, request one slice at 1 CPU and 4Gi, and submit one job past each share. The A10 manifest stays one job per team.
- [scripts/up.sh](../scripts/up.sh) and [scripts/install-queues.sh](../scripts/install-queues.sh): `--mig` selects those files and the capacity re-check.
- Tests in [tests/api/test_queues.py](../tests/api/test_queues.py) and [tests/api/test_bootstrap.py](../tests/api/test_bootstrap.py) for the filter, the slice quotas, the resource name, and validate. No live Lambda call.
- Short additions to [docs/architecture.md](architecture.md), [docs/getting-started.md](getting-started.md), and [docs/provisioning-flow.md](provisioning-flow.md).

## Done when

On a live A100, the DRA kubelet plugin is ready, a ResourceSlice lists seven `1g.5gb` slices, seven jobs are Running, and one job per team stays suspended. Each running log line reports a slice-sized `vram_total`. Then the instance is terminated. Unit tests cover the filter and the manifests without calling Lambda.
