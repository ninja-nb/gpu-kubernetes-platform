# Scripts

`deploy.sh` installs pinned RKE2 and the GPU Operator on the instance recorded in Terraform state. The chart deploys a GPUCluster and the DRA driver. ClusterPolicy, the device plugin, and the container toolkit stay off. It reads `public_ip` from `terraform output` and SSHes as `ubuntu`. Set `SSH_IDENTITY` to the private key that matches the key registered in Lambda. It does not call the Lambda API and does not launch an instance.

`status.sh` prints `nvidia-smi -L` and `kubectl get nodes` from that host.

`validate.sh` exits 0 only when `nvidia-smi` works, the node is Ready, `gpucluster/gpu-cluster` is ready, and a ResourceSlice lists at least one `gpu.nvidia.com` device. DRA devices are not in `node.status.allocatable`. A host driver older than 580 stops the install before RKE2 starts.

`destroy.sh` does not terminate the instance. Use `stop.sh` for that.

`install-queues.sh` installs Kueue and the three team jobs, then starts `cluster/kueue/keep-loaded.sh` on the instance. That loop deletes a finished team job and submits it again, so one job stays admitted and the other two stay queued. It also serves a read-only queue page on the instance at `127.0.0.1:9411`. Lambda does not accept public traffic on that port. Queue changes are appended to `/var/log/gpu-kubernetes-platform-load.log`.

`up.sh --mig` is the A100 40 GB proof. Before the first apply it refuses any type that `mig-capacity` would not list. It creates seven `1g.5gb` slices before RKE2 starts, installs `cluster/gpu-operator/values-mig.yaml`, and waits until a ResourceSlice lists seven `gpu.nvidia.com` devices with `profile=1g.5gb`. The device plugin and the container toolkit stay off. DCGM Exporter is off, and `gpu-cluster` stays `notReady`. Team A submits four jobs and teams B and C submit three, so seven jobs run and one job per team stays suspended. Slinky still installs, and its worker stays unscheduled until `bash scripts/demo.sh slurm`. `up.sh` without `--mig` is the whole-GPU path. When `terraform.tfvars` sets neither `image_family` nor `image_id`, apply uses `lambda-stack-24-04` so the host driver is 580 or newer.

`demo.sh` runs the MIG demo one step at a time. It exits unless `LAMBDA_API_KEY` is set and `SSH_IDENTITY` is a key file. It does not store either value.

```bash
export LAMBDA_API_KEY="..."
export SSH_IDENTITY="$HOME/.ssh/your-lambda-key"
bash scripts/demo.sh
bash scripts/demo.sh capacity
bash scripts/demo.sh up
bash scripts/demo.sh page
bash scripts/demo.sh batch
bash scripts/demo.sh stopbatch
bash scripts/demo.sh slurm
bash scripts/demo.sh stopslurm
bash scripts/demo.sh down
```

`stop-jobs.sh batch` stops the queue loader and deletes the team Jobs. `stop-jobs.sh slurm` cancels every Slurm job and stops the worker so it releases the GPU. The controller stays up. Neither command uninstalls Kueue or Slinky, and neither launches or terminates an instance.

`up.sh` is the bring-up wrapper. It runs `terraform init`, `terraform apply` with `confirm_paid_instance=true`, then `deploy.sh`, `validate.sh`, `install-queues.sh`, and `slinky/install.sh`. The Slurm worker does not take the GPU until the team jobs are gone. Export `LAMBDA_API_KEY` and `SSH_IDENTITY` first. Without `--yes`, Terraform still asks before apply. With `--yes` it passes `-auto-approve`. Running it again reuses the instance already in Terraform state, skips `deploy.sh` when `validate.sh` already passes, and does not start a second queue loader. When it finishes it prints the public IP, the hourly price, and opens an SSH tunnel to the queue page at `http://127.0.0.1:9411`. It also prints the Lambda Cloud console for guest-agent load charts, and a reminder to run `stop.sh` immediately. The instance is billed until it is terminated.

`stop.sh` closes local SSH sessions to the instance public IP, runs `terraform destroy -auto-approve`, and deletes `cluster/kubeconfig`. That terminates the instance and removes it from state. The deleted kubeconfig belongs to that instance, so the next `up.sh` copies a new one after RKE2 is installed. Export `LAMBDA_API_KEY` first. Guest `shutdown` does not stop billing.
