# Cluster

K3s and the NVIDIA GPU Operator, installed over SSH onto the instance Terraform already created. This directory does not launch or terminate instances.

K3s is pinned in `versions.env`. The API listens on the node so pods can reach the cluster service, and port 6443 is dropped for every other source. Use the SSH tunnel for kubectl. Traefik and ServiceLB are disabled. The GPU Operator chart is pinned and installed with `driver.enabled: false` because the Lambda image already has the driver. The toolkit is pointed at K3s' containerd socket.

```bash
export SSH_IDENTITY="$HOME/.ssh/id_ed25519_github_signing"
scripts/deploy.sh
```

Then open the tunnel and use the kubeconfig the installer wrote to `cluster/kubeconfig`:

```bash
ssh -i "$SSH_IDENTITY" -L 6443:127.0.0.1:6443 ubuntu@"$(terraform -chdir=terraform output -raw public_ip)"
export KUBECONFIG="$PWD/cluster/kubeconfig"
kubectl get nodes
```

`scripts/validate.sh` requires `nvidia-smi`, a Ready node, and allocatable `nvidia.com/gpu`.

`scripts/install-queues.sh` installs Kueue 0.21.0 and submits three PyTorch jobs. Team A has the only nominal GPU. Teams B and C borrow it when team A is idle, so only one job is admitted at a time.
