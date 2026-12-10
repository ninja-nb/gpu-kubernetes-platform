# Scripts

`deploy.sh` installs pinned K3s and the GPU Operator on the instance recorded in Terraform state. It reads `public_ip` from `terraform output` and SSHes as `ubuntu`. Set `SSH_IDENTITY` to the private key that matches the key registered in Lambda. It does not call the Lambda API and does not launch an instance.

`status.sh` prints `nvidia-smi -L` and `kubectl get nodes` from that host.

`validate.sh` exits 0 only when `nvidia-smi` works, the node is Ready, and `nvidia.com/gpu` is allocatable.

`destroy.sh` does not terminate the instance. Use `stop.sh` for that.

`up.sh` is the bring-up wrapper. It runs `terraform init`, `terraform apply` with `confirm_paid_instance=true`, then `deploy.sh` and `validate.sh`. Export `LAMBDA_API_KEY` and `SSH_IDENTITY` first. Without `--yes`, Terraform still asks before apply. With `--yes` it passes `-auto-approve`. When it finishes it prints the public IP, the hourly price, and a reminder to run `stop.sh` immediately. The instance is billed until it is terminated.

`stop.sh` closes local SSH sessions to the instance public IP, then runs `terraform destroy -auto-approve`. That terminates the instance and removes it from state. Export `LAMBDA_API_KEY` first. Guest `shutdown` does not stop billing.
