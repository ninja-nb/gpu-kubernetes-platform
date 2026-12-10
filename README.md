# Lambda GPU Kubernetes Platform

Single-node prototype of a GPU Kubernetes platform on [Lambda Cloud](https://docs.lambda.com/api/cloud). The finished system is meant to show instance provisioning, K3s, the NVIDIA GPU Operator, Kueue quotas, PyTorch jobs, and GPU metrics. This repository currently implements infrastructure provisioning and the tests around it.

This is not a highly available cluster. The first version is one GPU instance that can later gain worker nodes.

## Status

| Phase | State |
|---|---|
| 0. Repository, pins, and docs for what exists | Done |
| 1. Lambda API client and mocked tests | Done |
| 2. Terraform provider and instance lifecycle | Done |
| 3. Live apply, refresh, and destroy | Apply is supported. Destroy remains `terraform destroy` |
| 4. K3s, API on localhost | `scripts/deploy.sh` installs it on the existing instance |
| 5. GPU Operator, host driver | Same command. `driver.enabled` stays false |
| 6. Kueue and PyTorch jobs | `scripts/install-queues.sh` gives team A the only GPU. Teams B and C borrow it when it is idle |
| 7–8. Monitoring and full automation | Not started |

`scripts/deploy.sh` installs K3s and the GPU Operator on the instance already in Terraform state. It does not launch a second instance. `scripts/destroy.sh` still refuses to terminate anything.

## What works now

* List instance types, regions, SSH keys, and instances.
* Launch one instance, poll until it is `active` and has a public IP, and adopt that instance on retry instead of launching a second one.
* Terminate the exact instance id recorded in state.
* If a launch from this process never becomes ready, terminate that id so a failed apply does not leave an untracked billed instance.
* Respect the API limits: about one request per second, and one launch per 12 seconds. A second launch is not sent while the first is still in progress.

No official Terraform provider covers this API. [squat/lambda 0.1.3](https://registry.terraform.io/providers/squat/lambda/latest/docs) still defaults to `cloud.lambdalabs.com` and does not support `user_data`, image selection, or the adopt-or-terminate behavior above. Lifecycle is a small Go provider in `terraform/provider`.

## Layout

```
provisioning/lambda_api.py          API client and preflight CLI
terraform/                          root module
terraform/modules/lambda-instance/  one GPU instance
terraform/provider/                 Go provider
cluster/                            K3s and GPU Operator install over SSH
tests/api/                          mocked API and cluster install tests
tests/terraform/run.sh              mocked Go tests
```

Kueue, workloads, and monitoring are later phases. kubectl reaches the API through an SSH tunnel. Port 6443 is firewalled against the public internet.

## Cost

Lambda bills a running on-demand instance until it is terminated. `shutdown` inside the guest does not stop billing. The hourly price is `price_cents_per_hour` from the instance-types API and is printed as a Terraform output after a real apply. Root disk size is `storage_gib` on the instance type. The launch API has no disk-size field. Filesystem mounts are optional.

Do not run `terraform apply` until you have chosen a type and region that currently have capacity and you have set `confirm_paid_instance = true`.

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
