# Cluster

RKE2, the NVIDIA GPU Operator, Kueue, and Slinky, installed over SSH onto the instance Terraform already created. Files in this directory do not launch or terminate instances. `scripts/up.sh` does the launch and then calls the installers. `scripts/stop.sh` destroys the instance.

![From Terraform to the queue page](../docs/images/cluster-stack.png)

Terraform launches one Lambda GPU. RKE2 runs on that machine. The GPU Operator publishes the card through DRA, as one GPU or as seven `1g.5gb` slices. Kueue admits the team jobs. Slinky runs Slurm on the same node, and its worker stays Pending until those jobs release the GPU. The queue page shows both.

RKE2 is pinned in `versions.env`. The API listens on the node so pods can reach the cluster service, and port 6443 is dropped for every other source. Use the SSH tunnel for kubectl. Traefik and ServiceLB are disabled. The GPU Operator chart is pinned and installed with `driver.enabled: false` because the Lambda image already has the driver. That driver must be 580 or newer. An older driver stops the install, and this repo does not replace it. The chart deploys a GPUCluster and the DRA driver, and it does not deploy a ClusterPolicy or the device plugin. The toolkit is pointed at RKE2's containerd socket. Readiness is a ResourceSlice, not an allocatable `nvidia.com/gpu`.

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

One A100 40 GB, seven `1g.5gb` slices. List a type that has capacity first, put that type and region in `terraform.tfvars`, then:

```bash
.venv/bin/python provisioning/lambda_api.py mig-capacity
scripts/up.sh --yes --mig
```

`up.sh --mig` refuses a type that is not a 1× A100 40 GB with capacity. The host creates the seven slices before RKE2 starts. Team A submits four jobs and teams B and C submit three. Each asks for one `nvidia.com/mig-1g.5gb` slice, 1 CPU, and 4Gi. Kueue admits 3, 2, and 2.

`scripts/up.sh` installs Slinky after the team jobs. The Slurm worker does not take the GPU while those jobs are running.

```bash
scripts/stop-jobs.sh batch   # stop the loader and delete the team Jobs
scripts/stop-jobs.sh slurm   # cancel every Slurm job
```

`batch` lets the worker schedule. `slurm` clears the Slurm queue and leaves the worker pod in place, so the team jobs do not resume on their own. A finished Slurm job leaves `squeue`. The page shows a Slurm job while it is still running.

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
