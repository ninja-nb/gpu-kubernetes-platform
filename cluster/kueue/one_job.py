#!/usr/bin/env python3
"""Print one team Job from a multi-document manifest.

keep-loaded.sh uses this so a resubmit does not apply the other teams.
Those documents set spec.suspend: true. Applying them again clears the
unsuspend Kueue already made and Kubernetes deletes the running pod.
"""

from __future__ import annotations

import sys
from pathlib import Path


def job_document(text: str, namespace: str) -> str:
    docs = [doc.strip() for doc in text.split("\n---\n") if doc.strip()]
    marker = f"namespace: {namespace}\n"
    matched = [doc for doc in docs if marker in doc or doc.endswith(f"namespace: {namespace}")]
    if len(matched) != 1:
        raise SystemExit(f"expected one job document for {namespace}, found {len(matched)}")
    return matched[0] + "\n"


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) != 2:
        print("usage: one_job.py JOBS_YAML NAMESPACE", file=sys.stderr)
        return 2
    sys.stdout.write(job_document(Path(args[0]).read_text(encoding="utf-8"), args[1]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
