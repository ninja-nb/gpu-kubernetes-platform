# Cluster

RKE2, the NVIDIA GPU Operator, and Kueue, installed over SSH onto the instance Terraform already created. Files in this directory do not launch or terminate instances. `scripts/up.sh` does the launch and then calls the installers. `scripts/stop.sh` destroys the instance.

RKE2 is pinned in `versions.env`. The API listens on the node so pods can reach the cluster service, and port 6443 is dropped for every other source. Use the SSH tunnel for kubectl. Traefik and ServiceLB are disabled. The GPU Operator chart is pinned and installed with `driver.enabled: false` because the Lambda image already has the driver. That driver must be 580 or newer. An older driver stops the install, and this repo does not replace it. The chart deploys a GPUCluster and the DRA driver, and it does not deploy a ClusterPolicy or the device plugin. The toolkit is pointed at RKE2's containerd socket. Readiness is a ResourceSlice, not an allocatable `nvidia.com/gpu`.

```bash
export LAMBDA_API_KEY="..."
export SSH_IDENTITY="$HOME/.ssh/id_ed25519_github_signing"
scripts/up.sh
```

`scripts/up.sh` forwards the queue page to this machine. The page refreshes every 5 seconds:

```text
http://127.0.0.1:9411
```

The instance also serves that page on `127.0.0.1:9411`. Lambda's default firewall allows inbound SSH only, so `http://<public-ip>:9411` does not answer from the internet.

`cluster/kueue/queue_page.py` serves that page. It only runs `kubectl get` for cluster queues, workloads, and jobs. `cluster/kueue/keep-loaded.sh` deletes a finished team job and submits it again, so one job stays admitted and the other two stay queued. The loop log is `/var/log/gpu-kubernetes-platform-load.log` on the instance.

To install the cluster on an instance that is already in Terraform state, without launching another one:

```bash
export SSH_IDENTITY="$HOME/.ssh/id_ed25519_github_signing"
scripts/deploy.sh
scripts/validate.sh
scripts/install-queues.sh
```

Then open the tunnel and use the kubeconfig the installer wrote to `cluster/kubeconfig`:

```bash
ssh -i "$SSH_IDENTITY" -L 6443:127.0.0.1:6443 ubuntu@"$(terraform -chdir=terraform output -raw public_ip)"
export KUBECONFIG="$PWD/cluster/kubeconfig"
kubectl get nodes
```

`scripts/validate.sh` requires `nvidia-smi`, a Ready node, `gpucluster/gpu-cluster` ready, and one GPU device on a ResourceSlice.

`scripts/install-queues.sh` installs Kueue 0.21.0, submits three PyTorch jobs, and starts the loader and the queue page. Team A has the only nominal GPU. Teams B and C borrow it when team A is idle, so only one job is admitted at a time.

`scripts/up.sh --mig` uses `cluster/gpu-operator/values-mig.yaml` and `cluster/kueue/quotas-mig.yaml` instead. The host still creates seven `1g.5gb` slices before RKE2 starts. Team A submits four jobs and teams B and C submit three. Each asks for one `nvidia.com/mig-1g.5gb` slice, 1 CPU, and 4Gi. Kueue admits 3, 2, and 2, and the loader resubmits a finished job without clearing the one that is still suspended. `validate.sh --mig` requires seven `mig.nvidia.com` devices on a ResourceSlice.
