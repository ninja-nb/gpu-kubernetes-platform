# Cluster

RKE2, the NVIDIA GPU Operator, Kueue, and Slinky, installed over SSH onto the instance Terraform already created. Files in this directory do not launch or terminate instances. `scripts/up.sh` does the launch and then calls the installers. `scripts/stop.sh` destroys the instance.

![From Terraform to the queue page](../docs/images/cluster-stack.png)

Terraform launches one Lambda GPU. RKE2 runs on that machine. The GPU Operator publishes the card through DRA, as one GPU or as seven `1g.5gb` slices. Kueue admits the team jobs. Slinky runs Slurm on the same node, and its worker stays unscheduled until `bash scripts/demo.sh slurm`. The queue page shows both.

One GPU, one team at a time. Team A is admitted. Teams B and C stay queued.

![One GPU, one team at a time](../docs/images/one-gpu-one-team.png)

| Team | GPU quota | CPU | Memory | Jobs |
| --- | --- | --- | --- | --- |
| A | 1 | 8 | 48Gi | 1, admitted |
| B | 0, borrow 1 | 0, borrow 8 | 0, borrow 48Gi | 1, queued |
| C | 0, borrow 1 | 0, borrow 8 | 0, borrow 48Gi | 1, queued |

Three `train` jobs share the cohort. Kueue admits team A. Teams B and C borrow that GPU only while team A is idle.

One A100, seven `1g.5gb` slices. Each team owns its quota. Team A submits 4 batch jobs and is admitted 3. Teams B and C submit 3 and are admitted 2.

![Seven MIG slices, no borrowing](../docs/images/mig-slices.png)

RKE2 is pinned in `versions.env`. The API listens on the node so pods can reach the cluster service, and port 6443 is dropped for every other source. Use the SSH tunnel for kubectl. Traefik and ServiceLB are disabled. The GPU Operator chart is pinned and installed with `driver.enabled: false` because the Lambda image already has the driver. That driver must be 580 or newer. An older driver stops the install, and this repo does not replace it. The chart deploys a GPUCluster and the DRA driver, and it does not deploy a ClusterPolicy, the device plugin, or the container toolkit. Readiness is a ResourceSlice, not an allocatable `nvidia.com/gpu`.

## Versions

`scripts/up.sh` installs these pins on `lambda-stack-24-04`. Chart pins are in `cluster/versions.env` and `slinky/versions.env`. Operand tags are the defaults from GPU Operator v26.7.3, cert-manager v1.21.2, and Slinky 1.2.3. The same rows are in [docs/operator-versions.csv](../docs/operator-versions.csv).

| Component | Version | Image | Whole GPU | MIG |
| --- | --- | --- | --- | --- |
| RKE2 | v1.37.3+rke2r1 | | yes | yes |
| Helm | v3.19.4 | | yes | yes |
| NVIDIA GPU Operator | v26.7.3 | `nvcr.io/nvidia/gpu-operator:v26.7.3` | yes | yes |
| Node Feature Discovery | 0.20.1 | `registry.k8s.io/nfd/node-feature-discovery:v0.20.1` | yes | yes |
| DRA driver for NVIDIA GPUs | v0.5.1 | `nvcr.io/nvidia/dra-driver-nvidia-gpu:v0.5.1` | yes | yes |
| DRA validator | v26.7.3 | `nvcr.io/nvidia/gpu-operator:v26.7.3` | yes | yes |
| DCGM Exporter | 4.7.0-4.9.0 | `nvcr.io/nvidia/k8s/dcgm-exporter:4.7.0-4.9.0-distroless` | yes | no |
| Kueue | 0.21.0 | `registry.k8s.io/kueue/kueue:v0.21.0` | yes | yes |
| cert-manager controller | v1.21.2 | `quay.io/jetstack/cert-manager-controller:v1.21.2` | yes | yes |
| cert-manager webhook | v1.21.2 | `quay.io/jetstack/cert-manager-webhook:v1.21.2` | yes | yes |
| cert-manager cainjector | v1.21.2 | `quay.io/jetstack/cert-manager-cainjector:v1.21.2` | yes | yes |
| cert-manager startupapicheck | v1.21.2 | `quay.io/jetstack/cert-manager-startupapicheck:v1.21.2` | yes | yes |
| Slurm operator | 1.2.3 | `ghcr.io/slinkyproject/slurm-operator:1.2.3` | yes | yes |
| Slurm operator webhook | 1.2.3 | `ghcr.io/slinkyproject/slurm-operator-webhook:1.2.3` | yes | yes |
| Slurm operator CRDs | 1.2.3 | | yes | yes |
| Slurm controller (`slurmctld`) | 26.05 | `ghcr.io/slinkyproject/slurmctld:26.05-ubuntu26.04` | yes | yes |
| Slurm worker (`slurmd`) | 26.05 | `ghcr.io/slinkyproject/slurmd:26.05-ubuntu26.04` | yes | yes |
| Slurm REST API (`slurmrestd`) | 26.05 | `ghcr.io/slinkyproject/slurmrestd:26.05-ubuntu26.04` | yes | yes |
| PyTorch team jobs | 2.6.0 | `pytorch/pytorch:2.6.0-cuda12.6-cudnn9-runtime` | yes | yes |

These chart defaults stay off. `clusterPolicy.deployCR` is false, and the values turn the rest off.

| Component | Chart default | Why it stays off |
| --- | --- | --- |
| Operator-managed NVIDIA driver | 595.91.07 | `driver.enabled` is false. The Lambda image driver stays, and it must be 580 or newer. |
| NVIDIA Container Toolkit | v1.20.2 | ClusterPolicy is off. |
| NVIDIA Device Plugin | v0.20.2 | ClusterPolicy is off. The DRA driver publishes the GPU. |
| GPU Feature Discovery | v0.20.2 | ClusterPolicy is off. |
| MIG Manager | v0.15.2 | ClusterPolicy is off. With `--mig`, the host creates the `1g.5gb` slices before RKE2 starts. |
| Standalone DCGM | 4.7.0 | `dcgm.enabled` defaults to false. |
| ComputeDomains controller | v0.5.1 | `draDriver.computeDomains.enabled` is false. |
| DCGM Exporter on MIG | 4.7.0-4.9.0 | `cluster/gpu-operator/values-mig.yaml` sets `dcgmExporter.enabled` false. |
| KueueViz | 0.21.0 | `enableKueueViz` defaults to false. |
| Slurm accounting (`slurmdbd`) | 26.05 | `accounting.enabled` defaults to false. |
| Slurm login (`sackd`) | 26.05 | `loginsets` is empty. |

## Run it

From the repository root. `make test` does not call Lambda and does not create an instance.

```bash
export LAMBDA_API_KEY="..."
export SSH_IDENTITY="$HOME/.ssh/id_ed25519_github_signing"
make test
```

Copy `terraform/terraform.tfvars.example` to `terraform/terraform.tfvars` and set `instance_type_name`, `region_name`, `ssh_key_name`, and `image_family`. Use `image_family = "lambda-stack-24-04"`. The default Lambda Stack 22.04 image ships driver 570, and the install stops. When `terraform.tfvars` sets neither `image_family` nor `image_id`, `scripts/up.sh` passes `lambda-stack-24-04` itself. Leave `confirm_paid_instance = false`. The script turns it on for the apply it runs.

One whole GPU, one team at a time. `--yes` skips the Terraform prompt. The first run takes several minutes. The GPU Operator wait can take up to 15 minutes.

```bash
scripts/up.sh --yes
```

One A100 40 GB, seven `1g.5gb` slices. `scripts/demo.sh` runs that demo. It exits if `LAMBDA_API_KEY` or `SSH_IDENTITY` is missing.

```bash
export LAMBDA_API_KEY="..."
export SSH_IDENTITY="$HOME/.ssh/your-lambda-key"
bash scripts/demo.sh capacity
bash scripts/demo.sh up
bash scripts/demo.sh page
bash scripts/demo.sh batch
bash scripts/demo.sh stopbatch
bash scripts/demo.sh slurm
bash scripts/demo.sh stopslurm
bash scripts/demo.sh down
```

`capacity` lists a 1× A100 40 GB with capacity and does not launch. Put that type and region in `terraform.tfvars` before `up`. `up` is `scripts/up.sh --yes --mig`. The host creates the seven slices before RKE2 starts. Team A submits four jobs and teams B and C submit three. Each asks for one `nvidia.com/mig-1g.5gb` slice, 1 CPU, and 4Gi. Kueue admits 3, 2, and 2. The Slurm worker stays unscheduled until `slurm`.

`batch` stops the worker and starts the team jobs. `stopbatch` stops the loader and deletes those jobs. `slurm` starts the worker and submits one 5-minute job. `stopslurm` cancels Slurm jobs and stops the worker. The controller stays up. The team jobs do not resume on their own. A finished Slurm job leaves `squeue`. The page shows a Slurm job while it is still running.

When `up.sh` finishes it prints the public IP, the hourly price, and forwards the queue page to this machine. The page refreshes every 5 seconds:

```text
http://127.0.0.1:9411
```

The instance also serves that page on `127.0.0.1:9411`. Lambda's default firewall allows inbound SSH only, so `http://<public-ip>:9411` does not answer from the internet.

Billing continues until the instance is terminated. Guest shutdown does not stop it.

```bash
export LAMBDA_API_KEY="..."
scripts/stop.sh
```

## What ready means

`scripts/validate.sh` requires `nvidia-smi`, a Ready node, `gpucluster/gpu-cluster` ready, and one `gpu.nvidia.com` device with `type=gpu` on a ResourceSlice.

`scripts/validate.sh --mig` requires `nvidia-smi -L` to list MIG devices, the `nvidia-dra-driver-kubelet-plugin` DaemonSet ready, and seven ResourceSlice devices with driver `gpu.nvidia.com`, `type=mig`, and `profile=1g.5gb`. `gpu-cluster` stays `notReady` on that node. The operator validator claims a `type=gpu` device, and a fully partitioned A100 does not publish one. The DCGM exporter is disabled in `cluster/gpu-operator/values-mig.yaml` for the same reason.

DRA devices do not appear in `node.status.allocatable`.

## Install on an instance already in state

This does not launch another instance.

```bash
export SSH_IDENTITY="$HOME/.ssh/id_ed25519_github_signing"
scripts/deploy.sh
scripts/validate.sh
scripts/install-queues.sh
slinky/install.sh
```

For the A100 layout, pass `--mig` to each of those four commands.

`scripts/up.sh` already forwards port 6443. To open that tunnel yourself:

```bash
ssh -i "$SSH_IDENTITY" -f -N \
  -L 6443:127.0.0.1:6443 \
  -o BatchMode=yes -o IdentitiesOnly=yes -o ExitOnForwardFailure=yes \
  ubuntu@"$(terraform -chdir=terraform output -raw public_ip)"
export KUBECONFIG="$PWD/cluster/kubeconfig"
kubectl get nodes
kubectl get resourceslices
kubectl get deviceclass
kubectl get workloads,jobs -A
```

`scripts/install-queues.sh` installs Kueue 0.21.0, submits the team jobs, and starts the loader and the queue page. On the whole-GPU path, team A has the only nominal GPU. Teams B and C borrow it when team A is idle, so only one job is admitted at a time. On the MIG path the quotas are 3, 2, and 2, and the loader resubmits a finished job without clearing the one that is still suspended.

`cluster/kueue/queue_page.py` serves the queue page. It runs `kubectl get` for cluster queues, workloads, and jobs, and `sinfo` and `squeue` against the Slurm controller. `cluster/kueue/keep-loaded.sh` deletes a finished team job and submits it again. The loop log is `/var/log/gpu-kubernetes-platform-load.log` on the instance.
