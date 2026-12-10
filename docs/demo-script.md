# Demo script

The five-minute interview demo is not runnable yet. Phases 4–7 (K3s, GPU Operator, Kueue, PyTorch, Grafana) are not installed. Do not present screenshots or claim a GPU workload ran.

When those phases exist, the demo order is:

1. Show `terraform output`: instance id and public IP, and say the control plane is one node, not highly available.
2. Show the node Ready and `nvidia.com/gpu` allocatable, then `nvidia-smi` inside a validation container.
3. Submit the team A training job. Show the Kueue workload admitted, then the pod running.
4. Submit team B and team C. Show those workloads waiting while the GPU quota is taken. Say that waiting is Kueue admission, not the Kubernetes scheduler.
5. Let team A finish and show the next workload admitted.
6. Open the Grafana dashboard and show GPU utilization moving while the job runs.
7. Destroy and show the same instance id `terminated`.

Until then, the thing you can show is the mocked lifecycle: one launch, a retry that does not launch again, and a failed boot that terminates the instance id.
