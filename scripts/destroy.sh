#!/usr/bin/env bash
set -euo pipefail
echo "error: destroy.sh does not terminate instances. From terraform/, run: terraform destroy" >&2
exit 1
