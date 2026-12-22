# Getting started

Runbook for a clean checkout. The short overview is the [repository README](../README.md).

Single-node prototype of a GPU Kubernetes platform on [Lambda Cloud](https://docs.lambda.com/api/cloud). It provisions one GPU instance, installs RKE2 and the NVIDIA GPU Operator, keeps three Kueue team queues loaded with PyTorch jobs, and then installs Slinky. The Slurm worker stays unscheduled until `bash scripts/demo.sh slurm`.

This is not a highly available cluster. The first version is one GPU instance that can later gain worker nodes.

Lambda bills a running on-demand instance until it is terminated. `shutdown` inside the guest does not stop billing. `scripts/up.sh` launches one instance. `scripts/stop.sh` terminates it.

## Run it from a clean checkout

Clone the repository. Do not copy someone else's working tree. These files are gitignored and are different on every machine: `terraform/terraform.tfvars`, `terraform/terraform.tfstate` (and its backup), `terraform/dev.tfrc`, `cluster/kubeconfig`, `.venv/`, `gpu-kubernetes-platform-project-key.txt`, and a local `scripts/runme.sh` if you keep one. `scripts/demo.sh` is the demo sequence. Export `LAMBDA_API_KEY` and `SSH_IDENTITY` before you run it.

Run every command below from the repository root.

### 1. Install the tools

The scripts call `python3`, `terraform`, `go`, `ssh`, and `curl` from `PATH`. `python3` must be 3.11 or newer, because `scripts/deploy.sh` calls `python3` directly and does not use the virtualenv.

| Tool | Version | Used for |
|---|---|---|
| Go | 1.23 or newer | Building the local Terraform provider. First build downloads modules |
| Terraform | 1.5 or newer | Launching and destroying the instance |
| Python | 3.11 or newer | API preflight, tests, and the cluster installer |
| OpenSSH client | any current client | SSH to the instance and the queue-page tunnel |
| curl | any current client | Checking that `http://127.0.0.1:9411` is already open |
| make | any | `make test` only |

On macOS, Homebrew covers Go and Terraform. OpenSSH and curl are already installed.

```bash
brew install go terraform
python3 --version   # 3.11 or newer
go version          # go1.23 or newer
terraform version   # 1.5 or newer
```

Go and Terraform downloads: [go.dev/dl](https://go.dev/dl/) and [Terraform install](https://developer.hashicorp.com/terraform/install).

`kubectl` on the laptop is optional. The queue page does not need it.

### 2. Create a Lambda API key

Create a key in the [Lambda Cloud dashboard](https://cloud.lambda.ai/api-keys). Export it in the shell you use for the commands below. Do not put it in `terraform.tfvars`, a provider block, or git.

```bash
export LAMBDA_API_KEY="..."
```

### 3. Create an SSH key and register it

The instance login is `ubuntu`. The scripts pass `-o BatchMode=yes` and `-o IdentitiesOnly=yes`, so SSH will not prompt for a passphrase and will not try other keys from the agent. Use a key with no passphrase, or run `ssh-add` on that key before `scripts/up.sh`.

```bash
ssh-keygen -t ed25519 -f "$HOME/.ssh/gpu-kubernetes-platform" -N "" -C "gpu-kubernetes-platform"
export SSH_IDENTITY="$HOME/.ssh/gpu-kubernetes-platform"
```

Add the public key in the [Lambda SSH keys page](https://cloud.lambda.ai/ssh-keys). The name you give it there is `ssh_key_name` in the next step. The file to register is `~/.ssh/gpu-kubernetes-platform.pub`.

An existing key works too. `SSH_IDENTITY` must be the private key whose public half is already registered, and `ssh_key_name` must be the name Lambda shows for it.

### 4. Choose a 1-GPU type that has capacity

These commands read the API. They do not launch an instance. The virtualenv installs `certifi` because a python.org build on macOS does not use the system trust store.

```bash
python3 -m venv .venv
.venv/bin/pip install -r provisioning/requirements.txt
.venv/bin/python provisioning/lambda_api.py instance-types
.venv/bin/python provisioning/lambda_api.py ssh-keys
```

`instance-types` prints one object per type. Pick a row with `"gpus": 1` and a non-empty `regions_with_capacity_available` list. `price_cents_per_hour` is the on-demand price.

```json
{
  "name": "gpu_1x_a10",
  "gpus": 1,
  "price_cents_per_hour": 75,
  "regions_with_capacity_available": ["us-west-1"]
}
```

`ssh-keys` prints `name`. That string is `ssh_key_name`.

```bash
cp terraform/terraform.tfvars.example terraform/terraform.tfvars
```

Set these values in `terraform/terraform.tfvars`:

* `instance_type_name` — the `name` field from a 1-GPU row
* `region_name` — one region from that row's `regions_with_capacity_available`
* `ssh_key_name` — the `name` from `ssh-keys`
* `image_family` — `lambda-stack-24-04`. The default 22.04 image ships driver 570, and this cluster stops when the driver is older than 580.

Leave `confirm_paid_instance = false` in the file. `scripts/up.sh` passes `confirm_paid_instance=true` only for the apply it runs. Capacity can disappear between this listing and apply. If apply reports no capacity, list instance types again and change the type or region.

### 5. Run the checks that do not launch an instance

```bash
make test
```

`make test` runs pytest, the Go provider tests, and `terraform validate`. It does not call Lambda and does not create an instance. The first run builds the provider into `terraform/provider/mirror` and writes `terraform/dev.tfrc`. Both are gitignored. More detail is in [installation.md](installation.md).

### 6. Launch

`scripts/up.sh` builds the provider if needed, launches one billed instance (or reuses the one already in state), installs RKE2 and the GPU Operator, checks the GPU, installs Kueue, then installs Slinky, and forwards the queue page to this machine. The Slurm worker stays unscheduled until `bash scripts/demo.sh slurm`. The first run takes several minutes. The GPU Operator wait can take up to 15 minutes. Without `--yes`, Terraform asks you to type `yes` before apply.

```bash
export LAMBDA_API_KEY="..."
export SSH_IDENTITY="$HOME/.ssh/gpu-kubernetes-platform"
scripts/up.sh
```

`scripts/up.sh --yes` passes `-auto-approve`. Running it again reuses the instance in Terraform state, skips the install when `validate.sh` already passes, and does not start a second queue loader. A driver older than 580 stops the install.

When it finishes it prints the public IP, the hourly price, and this address:

```text
http://127.0.0.1:9411
```

Open that URL on this machine. It refreshes every 5 seconds and includes the Slurm queue. One team job is admitted. The other two stay queued. The Slurm worker stays unscheduled until `bash scripts/demo.sh slurm`. Lambda's firewall allows inbound SSH only, so `http://<public-ip>:9411` does not answer from the internet.

The load those jobs create is in the [Lambda Cloud console](https://cloud.lambda.ai/instances) for this instance. Guest-agent charts cover GPU, VRAM, CPU, memory, and Ethernet.

### A100 MIG

`scripts/demo.sh` is this run. It refuses to start unless `LAMBDA_API_KEY` and `SSH_IDENTITY` are set, and `SSH_IDENTITY` must be a file. `up` partitions one A100 40 GB into seven slices. Team A submits 4 jobs and teams B and C submit 3. Kueue admits 3, 2, and 2, and the extra job in each namespace stays suspended. It does not launch an A10, an H100, or a GH200.

Put the cheaper A100 type and region from `capacity` into `terraform.tfvars`, then:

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

`capacity` does not launch an instance. `up` calls `scripts/up.sh --yes --mig` and reuses the instance already in Terraform state. `page` opens `http://127.0.0.1:9411`. `batch` stops the Slurm worker and starts the team jobs. `stopbatch` stops those jobs. `slurm` starts the worker and submits one 5-minute job. `stopslurm` cancels that job and stops the worker. `down` terminates the instance.

On the instance, `nvidia-smi -L` lists one A100 and seven `MIG 1g.5gb` devices. Those seven slices are created before RKE2 starts. `kubectl` shows the DRA driver ready and seven `gpu.nvidia.com` devices with `profile=1g.5gb` on a ResourceSlice. Kueue admits 3, 2, and 2, and each running log reports a `vram_total` of about 5 GB. `gpu-cluster` stays `notReady` on that node. The Slurm worker stays unscheduled until `slurm`. The Lambda console still graphs one physical GPU. Details are in [a100-mig.md](a100-mig.md).

### Query the cluster

To query the API from the laptop, install `kubectl` and point it at the kubeconfig the installer wrote. The API server is reached through an SSH tunnel. A browser request to `https://127.0.0.1:6443` has no client certificate, so it returns Unauthorized.

```bash
export KUBECONFIG="$PWD/cluster/kubeconfig"
kubectl get nodes
```

On the instance, `sudo /var/lib/rancher/rke2/bin/kubectl --kubeconfig /etc/rancher/rke2/rke2.yaml` is enough:

```bash
ssh -i "$SSH_IDENTITY" ubuntu@"$(terraform -chdir=terraform output -raw public_ip)"
sudo /var/lib/rancher/rke2/bin/kubectl --kubeconfig /etc/rancher/rke2/rke2.yaml get clusterqueues
sudo /var/lib/rancher/rke2/bin/kubectl --kubeconfig /etc/rancher/rke2/rke2.yaml get workloads,jobs -A
```

### 7. Stop

Billing continues until the instance is terminated. Guest shutdown does not stop the charge. Run this from the same checkout. Terraform state is local to that directory.

```bash
export LAMBDA_API_KEY="..."
scripts/stop.sh
```

`scripts/stop.sh` closes local SSH sessions to the instance, runs `terraform destroy -auto-approve`, and deletes `cluster/kubeconfig`.

If this directory is gone while the instance is still running, terminate it from the Lambda dashboard, or from a new checkout that has `LAMBDA_API_KEY` set:

```bash
.venv/bin/python provisioning/lambda_api.py instances
.venv/bin/python provisioning/lambda_api.py terminate INSTANCE_ID
```

`scripts/destroy.sh` does not terminate anything. Use `scripts/stop.sh`.

## If a step fails

| What you see | What to do |
|---|---|
| `LAMBDA_API_KEY is not set` or `SSH_IDENTITY is not set` | Export both in the same shell, then run the script again |
| `SSH_IDENTITY is set but is not a file` | Point `SSH_IDENTITY` at the private key file, not the `.pub` file |
| SSH fails immediately with `Permission denied` or `passphrase` | The key is not registered under `ssh_key_name`, or it has a passphrase. Register `gpu-kubernetes-platform.pub`, or run `ssh-add "$SSH_IDENTITY"` and retry |
| Terraform asks for `region_name` or `ssh_key_name` | `terraform/terraform.tfvars` is missing. Copy the example and fill the values |
| Apply says the region has no capacity | Run `instance-types` again and pick a type and region that list capacity now |
| `python3` cannot install packages, or HTTPS calls fail with a certificate error | Use the virtualenv in step 4. `deploy.sh` still needs a `python3` of 3.11 or newer on `PATH`; the installer itself uses only the standard library |
| `http://127.0.0.1:9411` does not load | `scripts/up.sh` opens the tunnel at the end. Run `scripts/up.sh` again. It reuses the instance. Do not browse `http://<public-ip>:9411` |

## What the scripts do

| Script | Effect |
|---|---|
| `scripts/demo.sh` | MIG demo. Requires `LAMBDA_API_KEY` and `SSH_IDENTITY`. Steps are `capacity`, `up`, `page`, `batch`, `stopbatch`, `slurm`, `stopslurm`, and `down` |
| `scripts/up.sh` | Apply, install RKE2 and the GPU Operator, validate, load the queues, install Slinky, open the tunnel. Adds a billed instance when state is empty |
| `scripts/up.sh --mig` | Same path on a 1× A100 40 GB. Seven `1g.5gb` slices are created before RKE2 starts. Kueue admits 3, 2, and 2 |
| `scripts/stop.sh` | Close local SSH sessions and `terraform destroy -auto-approve` |
| `scripts/demo.sh batch` | Stop the Slurm worker and start the team jobs |
| `scripts/demo.sh stopbatch` | Stop the loader and delete the team Jobs |
| `scripts/demo.sh slurm` | Start the Slurm worker and submit one 5-minute job |
| `scripts/demo.sh stopslurm` | Cancel every Slurm job and stop the worker. The controller stays up |
| `scripts/stop-jobs.sh batch` | Same stop as `demo.sh stopbatch`, without starting anything else |
| `scripts/stop-jobs.sh slurm` | Same stop as `demo.sh stopslurm` |
| `scripts/deploy.sh` | Install RKE2 and the GPU Operator on the instance already in state |
| `scripts/install-queues.sh` | Install Kueue and keep the three team jobs loaded |
| `slinky/install.sh` | Install cert-manager, the Slurm operator, and the Slurm chart |
| `scripts/validate.sh` | Require `nvidia-smi`, a Ready node, a ready GPUCluster, and one GPU device on a ResourceSlice |
| `scripts/destroy.sh` | Refuses to terminate. Use `scripts/stop.sh` |

`driver.enabled` stays false. The Lambda image already has the NVIDIA driver, and it must be 580 or newer. ClusterPolicy, the device plugin, and the container toolkit stay off. Readiness is a ResourceSlice. Team A has the only GPU. Teams B and C borrow it when it is idle, so one job runs at a time. Finished jobs are submitted again. Slinky installs after that, and its worker stays unscheduled until `bash scripts/demo.sh slurm`.

No official Terraform provider covers this API. [squat/lambda 0.1.3](https://registry.terraform.io/providers/squat/lambda/latest/docs) still defaults to `cloud.lambdalabs.com` and does not support `user_data`, image selection, or the adopt-or-terminate behavior here. Lifecycle is a small Go provider in `terraform/provider`.

## Layout

```
provisioning/lambda_api.py          API client and preflight CLI
terraform/                          root module
terraform/modules/lambda-instance/  one GPU instance
terraform/provider/                 Go provider
cluster/                            RKE2, GPU Operator, Kueue, versions, and the queue page
slinky/                             Slurm operator and the Slurm chart
scripts/demo.sh                     MIG demo: capacity, up, batch, slurm, down
scripts/up.sh                       apply, deploy, validate, queues, then Slinky
scripts/stop.sh                     terraform destroy
tests/api/                          mocked API and cluster install tests
tests/terraform/run.sh              mocked Go tests
docs/installation.md                provider build and credential notes
docs/provisioning-flow.md           launch, driver, RKE2, queues, and Slinky
docs/architecture.md                provider, cluster, and quota design
docs/a100-mig.md                    seven-slice A100 run
docs/troubleshooting.md             launch, GPU, and queue failures
docs/slurm-troubleshooting.md       production Slurm failures
docs/gpu-operator-troubleshooting.md production GPU Operator failures
cluster/README.md                   install steps and pinned versions
docs/getting-started.md             this runbook
```

## Cost

The hourly price is `price_cents_per_hour` from the instance-types API and is printed as a Terraform output after apply. Root disk size is `storage_gib` on the instance type. The launch API has no disk-size field. Filesystem mounts are optional.

Do not run `scripts/up.sh` or `terraform apply` until you have chosen a type and region that currently have capacity. When you are done looking, run `scripts/stop.sh`.
