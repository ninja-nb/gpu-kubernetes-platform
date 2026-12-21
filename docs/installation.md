# Installation

Phases 0–2 install a local Terraform provider and a Python client. They do not create a GPU instance.

## Requirements

* Go 1.23 or newer
* Python 3.11 or newer
* Terraform 1.5 or newer
* A Lambda Cloud API key, only when you are ready to call the live API

## Credentials

Create a key in the Lambda Cloud dashboard. Export it in the shell you use for Terraform:

```bash
export LAMBDA_API_KEY="..."
```

The provider reads that variable when the `api_key` argument is left unset. Do not put the key in `terraform.tfvars`, a provider block, or git. `terraform.tfvars` is gitignored. If you set `api_key` in the provider block, Terraform stores that sensitive value in state.

The provider does not write `LAMBDA_API_KEY` into state when the provider block is empty. State still contains the instance id, IP address, and cloud-init user data. Keep `terraform.tfstate` local and uncommitted. Do not send it to an unencrypted backend.

## Build the provider

```bash
terraform/provider/install-local.sh
export TF_CLI_CONFIG_FILE="$PWD/terraform/dev.tfrc"
cd terraform
terraform init -backend=false
terraform fmt -check -recursive
terraform validate
```

`dev.tfrc` is generated and gitignored. It points Terraform at a local filesystem mirror of the provider, so init does not contact a registry. The provider lock file is also gitignored because the binary is built on each machine. `terraform validate` does not call Lambda.

## See what you can launch

These commands read the API. They do not launch an instance.

```bash
python provisioning/lambda_api.py instance-types
python provisioning/lambda_api.py regions
python provisioning/lambda_api.py ssh-keys
```

Copy `terraform/terraform.tfvars.example` to `terraform/terraform.tfvars` and set:

* `region_name` to a region that lists capacity for the type you want
* `instance_type_name` to a current 1-GPU type
* `ssh_key_name` to a key name that already exists in the account

Leave `confirm_paid_instance = false`. With that value, plan and apply stop before creating an instance.

## What apply does

`terraform apply` with `confirm_paid_instance = true` launches one billed instance, waits until status is `active` and a public IP is present, and stores the instance id. First boot runs `provisioning/cloud-init.yaml`, which installs the [Lambda guest agent](https://docs.lambda.com/public-cloud/guest-agent/) and requires `lambda-guest-agent.service` to be active. Changing that file changes `user_data`, and the provider replaces the instance. `terraform refresh` reads that id. `terraform destroy` posts that id to `/instance-operations/terminate` and waits until the status is `terminated` or the instance is gone.

Do not run apply, launch, or terminate until you explicitly decide to pay for one instance. A failed create from this provider terminates the instance it just launched when that instance does not become ready. If termination itself fails, the error includes the instance id so it can be terminated from the Lambda dashboard or with:

```bash
python provisioning/lambda_api.py terminate INSTANCE_ID
```

That command is billed-side cleanup. It is not part of the test suite.

## Cluster on the instance that is already running

`scripts/deploy.sh` does not create an instance. It SSHes to `terraform output public_ip`, checks `nvidia-smi`, refuses a driver older than 580, installs RKE2, firewalls port 6443, and installs the GPU Operator with the host driver left in place. The chart deploys a GPUCluster and the DRA driver. ClusterPolicy, the device plugin, and the container toolkit stay off. Kueue and Slinky are later steps in `scripts/up.sh`.

```bash
export SSH_IDENTITY="$HOME/.ssh/id_ed25519_github_signing"
export TF_CLI_CONFIG_FILE="$PWD/terraform/dev.tfrc"
scripts/deploy.sh
scripts/validate.sh
```

`validate.sh` is the check that the node is Ready, `gpucluster/gpu-cluster` is ready, and a ResourceSlice lists a GPU device. Keep the SSH tunnel open before using kubectl from this machine. See [cluster/README.md](../cluster/README.md).

## Tests

```bash
python3 -m pytest -q
tests/terraform/run.sh
```

The pytest suite and the Go tests use fakes. Neither reads `LAMBDA_API_KEY` from the network.
