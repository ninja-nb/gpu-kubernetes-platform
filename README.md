# Lambda GPU Kubernetes Platform

Single-node prototype of a GPU Kubernetes platform on [Lambda Cloud](https://docs.lambda.com/api/cloud). It provisions one GPU instance, installs K3s and the NVIDIA GPU Operator, and keeps three Kueue team queues loaded with PyTorch jobs.

This is not a highly available cluster. The first version is one GPU instance that can later gain worker nodes.

## Status

| Phase | State |
|---|---|
| 0. Repository, pins, and docs for what exists | Done |
| 1. Lambda API client and mocked tests | Done |
| 2. Terraform provider and instance lifecycle | Done |
| 3. Live apply, refresh, and destroy | `scripts/up.sh` applies. `scripts/stop.sh` runs `terraform destroy -auto-approve` |
| 4. K3s, API on localhost | `scripts/deploy.sh` installs it on the existing instance |
| 5. GPU Operator, host driver | Same command. `driver.enabled` stays false |
| 6. Kueue and PyTorch jobs | `scripts/install-queues.sh` gives team A the only GPU. Teams B and C borrow it when it is idle. `cluster/kueue/keep-loaded.sh` resubmits a job when it finishes |
| 7. Queue page | `http://127.0.0.1:9411` through the SSH tunnel `scripts/up.sh` opens. Lambda allows inbound SSH only |
| 8. Bring-up and teardown | `scripts/up.sh` runs apply, deploy, validate, and the queues. `scripts/stop.sh` terminates the instance |

`scripts/up.sh` launches one billed instance, installs the cluster, checks the GPU, and keeps the queues loaded. It prints the public IP, the hourly price, and forwards the queue page to `http://127.0.0.1:9411`. `scripts/stop.sh` closes local SSH sessions to that IP and destroys the Terraform infrastructure. `scripts/destroy.sh` still refuses to terminate anything. `scripts/deploy.sh` alone does not launch a second instance.

## What works now

* List instance types, regions, SSH keys, and instances.
* Launch one instance, poll until it is `active` and has a public IP, and adopt that instance on retry instead of launching a second one.
* Terminate the exact instance id recorded in state.
* If a launch from this process never becomes ready, terminate that id so a failed apply does not leave an untracked billed instance.
* Respect the API limits: about one request per second, and one launch per 12 seconds. A second launch is not sent while the first is still in progress.
* Install K3s, the GPU Operator, and Kueue on that instance, then keep one team job admitted and the other two queued.
* Show the queues at `http://127.0.0.1:9411` through an SSH tunnel. Ports 6443 and 9411 stay closed to the public internet.

No official Terraform provider covers this API. [squat/lambda 0.1.3](https://registry.terraform.io/providers/squat/lambda/latest/docs) still defaults to `cloud.lambdalabs.com` and does not support `user_data`, image selection, or the adopt-or-terminate behavior above. Lifecycle is a small Go provider in `terraform/provider`.

## Layout

```
provisioning/lambda_api.py          API client and preflight CLI
terraform/                          root module
terraform/modules/lambda-instance/  one GPU instance
terraform/provider/                 Go provider
cluster/                            K3s, GPU Operator, Kueue, and the queue page
scripts/up.sh                       apply, deploy, validate, and keep the queues loaded
scripts/stop.sh                     terraform destroy
tests/api/                          mocked API and cluster install tests
tests/terraform/run.sh              mocked Go tests
```

kubectl and the queue page are both reached through an SSH tunnel. Lambda's default firewall allows inbound SSH and drops every other port, including 6443 and 9411. The queue page shows who is admitted and who is waiting at `http://127.0.0.1:9411`. Guest-agent charts for GPU, VRAM, CPU, memory, and Ethernet are in the [Lambda Cloud console](https://cloud.lambda.ai/instances).

## Cost

Lambda bills a running on-demand instance until it is terminated. `shutdown` inside the guest does not stop billing. The hourly price is `price_cents_per_hour` from the instance-types API and is printed as a Terraform output after a real apply. Root disk size is `storage_gib` on the instance type. The launch API has no disk-size field. Filesystem mounts are optional.

Do not run `scripts/up.sh` or `terraform apply` until you have chosen a type and region that currently have capacity. `scripts/up.sh` sets `confirm_paid_instance=true` for that apply. When it finishes, stop the instance with `scripts/stop.sh`. Guest shutdown does not stop the charge.

## Next command, without launching

See [docs/installation.md](docs/installation.md). The local checks are:

```bash
make test
```

`make test` uses the Python on your `PATH` for pytest. If that interpreter cannot install packages, use the repo virtualenv:

```bash
python3 -m venv .venv
.venv/bin/pip install -r provisioning/requirements.txt
.venv/bin/python -m pytest tests/api -q
```
