The queue and training-job manifests are checked by `tests/api/test_queues.py`. Those tests do not contact the cluster.

On a live instance, `scripts/install-queues.sh` applies these manifests, `cluster/kueue/keep-loaded.sh` resubmits a team job after it finishes, and `cluster/kueue/queue_page.py` shows the Kueue queues and the Slurm queue at `http://127.0.0.1:9411` after `scripts/up.sh` opens the SSH tunnel.
