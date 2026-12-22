# Architecture

## What this repository does today

```
developer
    |
    v
GitHub repository
    |
    +-- Python client (preflight, tests)
    |
    v
Terraform
    |
    v
Go provider  --HTTP-->  Lambda Cloud API
    |
    v
one on-demand GPU instance (only after an approved apply)
    |
    v
RKE2 + NVIDIA GPU Operator, then Kueue and three PyTorch jobs, then Slinky
```

The provider is the lifecycle owner. Create, refresh, and destroy go through `lambda_instance`. A `local-exec` provisioner is not used to launch or terminate. An external data source is not used as a stand-in for that lifecycle.

The Python client in `provisioning/lambda_api.py` is the same contract, used for preflight and for tests. Terraform does not shell out to it.

## API behavior the provider relies on

Documented by [Lambda Cloud API](https://docs.lambda.com/api/cloud):

* `POST /instance-operations/launch` returns `instance_ids` immediately. The instance is then `booting` until it is `active` and has an IP.
* Launch is not idempotent. The provider lists instances and adopts one with the same name and tag `managed-by=gpu-kubernetes-platform` before it launches. A name that exists without that tag is an error, so a retry cannot create a second instance beside one it does not own.
* While a launch from this process is in progress, another launch is refused.
* General requests are spaced to about one per second. Launch requests are spaced by at least 12 seconds. HTTP 429 and lost launch responses look up the name before sending another launch.
* `POST /instance-operations/terminate` with `{"instance_ids":["..."]}` terminates that id. Destroy polls until `terminated` or HTTP 404.
* `POST /instances/{id}` can change the name and tags. Region, type, SSH key, image, user data, and filesystems replace the instance, which means destroy of the old id and create of a new one.
* Root disk size is not a launch field. `storage_gib` comes back on the instance type.

The provider does not store the Jupyter token.

## Why a custom provider

There is no official Lambda Terraform provider. The community provider last published in October 2024 targets `cloud.lambdalabs.com` and does not expose user data or image selection, and it does not implement the adopt-and-cleanup rules above. Those rules are the difference between a retry and a second billed GPU.

## Cluster on that instance

The node is Ubuntu from `lambda-stack-24-04`. That image already has an NVIDIA driver. The driver must be 580 or newer. An older driver stops the install, and this repo does not replace it. When `terraform.tfvars` sets neither `image_family` nor `image_id`, `scripts/up.sh` passes `lambda-stack-24-04` itself. RKE2 is a single server. The API is reachable through an SSH tunnel rather than the public internet. The NVIDIA GPU Operator is pinned and told to use the host driver (`driver.enabled: false`). It deploys a GPUCluster named `gpu-cluster` and the DRA driver. ClusterPolicy, the device plugin, and the container toolkit stay off. Kueue gives team A a nominal GPU quota of 1 and lets teams B and C borrow that GPU only while it is idle. PyTorch jobs request `nvidia.com/gpu: 1` in both requests and limits. Kueue charges the request. Slinky installs after those jobs: cert-manager v1.21.2, slurm-operator 1.2.3, and Slurm 26.05. The Slurm worker stays unscheduled until `bash scripts/demo.sh slurm`. Pins are in `cluster/versions.env` and `slinky/versions.env`, and the full list is in [cluster/README.md](../cluster/README.md). `scripts/up.sh` installs this stack after apply. `scripts/validate.sh` requires `nvidia-smi`, a Ready node, `gpucluster/gpu-cluster` ready, and one GPU device on a ResourceSlice. DRA devices do not appear in `node.status.allocatable`.

Adding workers means more `lambda_instance` resources that join the existing RKE2 server. The operator and Kueue stay cluster-scoped. This repository is the single-node version of that design.

`scripts/up.sh --mig` is a separate profile for one A100 40 GB. The host creates seven `1g.5gb` slices before RKE2 starts. The same GPUCluster publishes those slices as `gpu.nvidia.com` devices with `type=mig` and `profile=1g.5gb`. A DeviceClass maps them to `nvidia.com/mig-1g.5gb`. DCGM Exporter stays off, and `gpu-cluster` stays `notReady` because the validator looks for a `type=gpu` device. Team quotas are 3, 2, and 2 slices, with no borrowing. Team A submits 4 jobs and teams B and C submit 3, each asking for one slice, so seven jobs run and one job per team stays suspended. Slinky still installs afterward, and its worker stays unscheduled until `bash scripts/demo.sh slurm`. The A10 whole-GPU path stays the default. The plan and the checks are in [a100-mig.md](a100-mig.md).

## Kueue terms

* A LocalQueue is the namespace object a job submits to.
* A ClusterQueue holds quota.
* A ResourceFlavor describes the hardware.
* Admission means Kueue allows the job to create pods. The Kubernetes scheduler still has to place those pods on a node with a free GPU.

Nominal quota is the guaranteed share. Borrowing uses quota in the same cohort that nobody is using. With one physical GPU, the cohort nominal total stays 1 so a second GPU job waits instead of being admitted.
