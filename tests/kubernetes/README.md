The cluster installer tests live in `tests/api/test_bootstrap.py` so the existing pytest path collects them. They use a fake SSH runner and do not contact the instance.

Live bring-up is `scripts/up.sh`. It applies Terraform, runs `scripts/deploy.sh` and `scripts/validate.sh`, then `scripts/install-queues.sh` and `slinky/install.sh`. `scripts/stop.sh` destroys that instance.
