# Scripts

`deploy.sh` installs pinned K3s and the GPU Operator on the instance recorded in Terraform state. It reads `public_ip` from `terraform output` and SSHes as `ubuntu`. Set `SSH_IDENTITY` to the private key that matches the key registered in Lambda. It does not call the Lambda API and does not launch an instance.

`status.sh` prints `nvidia-smi -L` and `kubectl get nodes` from that host.

`validate.sh` exits 0 only when `nvidia-smi` works, the node is Ready, and `nvidia.com/gpu` is allocatable.

`destroy.sh` does not terminate the instance. Termination remains `terraform destroy` from `terraform/`.
