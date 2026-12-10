# Troubleshooting

GPU, Kubernetes, and Kueue symptoms below are listed so the later phases have a place to record them. The checks that work today are the Lambda and Terraform ones.

## Terraform plan wants to launch and you did not mean to

`confirm_paid_instance` defaults to false. Plan stops with the precondition error until that value is true. Leave it false until you intend to pay for an instance.

## Apply failed and an instance may still be running

Read the error. If it contains an instance id, the provider already tried to terminate it. Confirm in the Lambda dashboard or with:

```bash
python provisioning/lambda_api.py instances
```

Terminate the id you recognise. Do not launch another copy until that instance is `terminated`. `terraform apply` again will adopt a managed instance with the same name instead of launching a second one. It will refuse to launch if a live instance already has that name and does not have the tag `managed-by=lambda-gpu-platform`.

## Refresh removed the instance from state

A status of `terminated`, or HTTP 404, drops the resource from state. The next apply would launch a new billed instance. Destroy is a no-op once the id is gone. Check the dashboard before applying again.

## 429 or a slow launch

The API allows about one request per second and one launch every 12 seconds. The client waits and, on a launch error that might have succeeded, lists instances by name before posting another launch. Do not put a retry loop around `terraform apply` that starts a second process while the first is still waiting.

## State and credentials

State holds the instance id, addresses, and user data. It does not need to hold the API key when the provider block is empty and `LAMBDA_API_KEY` is set in the environment. Do not commit `terraform.tfstate`, `dev.tfrc`, or `*.tfvars`.

## Guest shutdown did not stop billing

`sudo shutdown` does not terminate a Lambda instance. Billing continues until the API terminate call finishes. Use `terraform destroy` once destroy is implemented against a real instance, or `python provisioning/lambda_api.py terminate INSTANCE_ID`.

## Later phases

These are not implemented. When they are, start here:

* `nvidia-smi` fails on the host: stop before installing K3s. Lambda's image is expected to already have a driver.
* The node has no `nvidia.com/gpu`: the device plugin or the container toolkit integration failed. Do not install a second driver on top of a working host driver.
* A GPU container exits before its process starts: check for a container-toolkit hook the host toolkit does not support.
* A job stays pending: separate Kueue admission (`kubectl get workloads`) from the Kubernetes scheduler (`kubectl describe pod`).
* A Kueue workload is never created: the job is missing `kueue.x-k8s.io/queue-name`.
