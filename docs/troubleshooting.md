# Troubleshooting

Lambda, Terraform, GPU, Kubernetes, and Kueue checks for the cluster `scripts/up.sh` installs. The runbook is [getting-started.md](getting-started.md). Production Slurm failures are in [slurm-troubleshooting.md](slurm-troubleshooting.md). Production GPU Operator failures are in [gpu-operator-troubleshooting.md](gpu-operator-troubleshooting.md).

## Terraform plan wants to launch and you did not mean to

`confirm_paid_instance` defaults to false. Plan stops with the precondition error until that value is true. Leave it false until you intend to pay for an instance.

## Apply failed and an instance may still be running

Read the error. If it contains an instance id, the provider already tried to terminate it. Confirm in the Lambda dashboard or with:

```bash
python provisioning/lambda_api.py instances
```

Terminate the id you recognise. Do not launch another copy until that instance is `terminated`. `terraform apply` again will adopt a managed instance with the same name instead of launching a second one. It will refuse to launch if a live instance already has that name and does not have the tag `managed-by=gpu-kubernetes-platform`.

## Refresh removed the instance from state

A status of `terminated`, or HTTP 404, drops the resource from state. The next apply would launch a new billed instance. Destroy is a no-op once the id is gone. Check the dashboard before applying again.

## 429 or a slow launch

The API allows about one request per second and one launch every 12 seconds. The client waits and, on a launch error that might have succeeded, lists instances by name before posting another launch. Do not put a retry loop around `terraform apply` that starts a second process while the first is still waiting.

## State and credentials

State holds the instance id, addresses, and user data. It does not need to hold the API key when the provider block is empty and `LAMBDA_API_KEY` is set in the environment. Do not commit `terraform.tfstate`, `dev.tfrc`, or `*.tfvars`.

## Guest shutdown did not stop billing

`sudo shutdown` does not terminate a Lambda instance. Billing continues until the API terminate call finishes. Use `scripts/stop.sh`, which runs `terraform destroy`, or `python provisioning/lambda_api.py terminate INSTANCE_ID`.

## GPU, Kubernetes, and Kueue

* `nvidia-smi` fails on the host: stop before installing RKE2. `lambda-stack-24-04` is expected to already have a driver.
* The driver is older than 580: the install stops. This repo does not replace the Lambda driver. The default 22.04 stack image ships driver 570.
* `gpucluster/gpu-cluster` is not ready on the whole-GPU path, or no ResourceSlice lists a GPU device: the DRA driver did not publish a device. ClusterPolicy and the container toolkit are not installed. DRA devices do not appear in `node.status.allocatable`. Do not install a second driver on top of a working host driver.
* On `--mig`, `gpu-cluster` stays `notReady`. The validator looks for a `type=gpu` device, and a fully partitioned A100 publishes only `type=mig` slices. Readiness there is the DRA kubelet plugin plus seven `1g.5gb` devices.
* A GPU container exits before its process starts: the operator does not install the container toolkit. Check the toolkit that `lambda-stack-24-04` already has on the host.
* A team job stays pending: separate Kueue admission (`kubectl get workloads`) from the Kubernetes scheduler (`kubectl describe pod`).
* A Kueue workload is never created: the job is missing `kueue.x-k8s.io/queue-name`.
* The Slurm worker stays unscheduled while team jobs are running: that is the installed layout. `bash scripts/demo.sh batch` runs the team jobs. `bash scripts/demo.sh stopbatch` stops them. `bash scripts/demo.sh slurm` starts the worker and submits one job. `bash scripts/demo.sh stopslurm` cancels Slurm jobs and stops the worker so the GPU is free again. The controller stays up. `demo.sh` exits if `LAMBDA_API_KEY` or `SSH_IDENTITY` is missing.
