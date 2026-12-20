#!/usr/bin/env python3
"""Print one team Job from a multi-document manifest.

keep-loaded.sh uses this so a resubmit does not apply the other teams.
Those documents set spec.suspend: true. Applying them again clears the
unsuspend Kueue already made and Kubernetes deletes the running pod.
"""

from __future__ import annotations

import sys
from pathlib import Path

GPU_LIMIT = 'nvidia.com/gpu: "1"'
MIG_LIMIT = 'nvidia.com/mig-1g.5gb: "1"'
# One more job than the slice quota, so one job per team stays suspended.
# 1 CPU and 4Gi fit inside the 8 CPU / 40Gi queue quota, so the extra job
# waits on the slice count. 7 admitted pods fit on the 1x A100 host.
MIG_JOB_COUNTS = {"team-a": 4, "team-b": 3, "team-c": 3}


def _documents(text: str) -> list[str]:
    return [doc.strip() for doc in text.split("\n---\n") if doc.strip()]


def _namespace(doc: str) -> str:
    for line in doc.splitlines():
        if line.startswith("  namespace: "):
            return line.split(": ", 1)[1].strip()
    raise SystemExit("job document has no namespace")


def _shrink_for_slice_quota(doc: str) -> str:
    doc = doc.replace('cpu: "8"', 'cpu: "1"', 2)
    doc = doc.replace("memory: 32Gi", "memory: 4Gi", 1)
    doc = doc.replace("memory: 40Gi", "memory: 8Gi", 1)
    doc = doc.replace("host_mib = 24576", "host_mib = 1024", 1)
    doc = doc.replace("cpu_threads = 8", "cpu_threads = 1", 1)
    return doc


def _named_copy(doc: str, name: str) -> str:
    marker = "\n  name: train\n"
    if marker not in doc:
        raise SystemExit("job document has no metadata name train")
    return doc.replace(marker, f"\n  name: {name}\n", 1)


def jobs_for_mig(text: str) -> str:
    found = text.count(GPU_LIMIT)
    if found != 6:
        raise SystemExit(f"expected 6 whole-GPU requests and limits, found {found}")
    copies: list[str] = []
    for doc in _documents(text.replace(GPU_LIMIT, MIG_LIMIT)):
        namespace = _namespace(doc)
        count = MIG_JOB_COUNTS.get(namespace)
        if count is None:
            raise SystemExit(f"no MIG job count for {namespace}")
        shrunk = _shrink_for_slice_quota(doc)
        for index in range(1, count + 1):
            copies.append(_named_copy(shrunk, f"train-{index}"))
    return "\n---\n".join(copies) + "\n"


def job_document(text: str, namespace: str, name: str | None = None) -> str:
    marker = f"namespace: {namespace}\n"
    matched = [doc for doc in _documents(text) if marker in doc or doc.endswith(f"namespace: {namespace}")]
    if name is not None:
        name_marker = f"\n  name: {name}\n"
        matched = [doc for doc in matched if name_marker in doc]
    if len(matched) != 1:
        label = f"{namespace}/{name}" if name else namespace
        raise SystemExit(f"expected one job document for {label}, found {len(matched)}")
    return matched[0] + "\n"


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    render_mig = False
    one_mig = False
    if args and args[0] == "--render-mig":
        render_mig = True
        args = args[1:]
    elif args and args[0] == "--mig":
        one_mig = True
        args = args[1:]
    if render_mig:
        if len(args) != 1:
            print("usage: one_job.py --render-mig JOBS_YAML", file=sys.stderr)
            return 2
        sys.stdout.write(jobs_for_mig(Path(args[0]).read_text(encoding="utf-8")))
        return 0
    if one_mig and len(args) == 3:
        text = jobs_for_mig(Path(args[0]).read_text(encoding="utf-8"))
        sys.stdout.write(job_document(text, args[1], args[2]))
        return 0
    if len(args) != 2:
        print("usage: one_job.py [--mig] JOBS_YAML NAMESPACE [NAME]", file=sys.stderr)
        return 2
    text = Path(args[0]).read_text(encoding="utf-8")
    if one_mig:
        text = jobs_for_mig(text)
    sys.stdout.write(job_document(text, args[1]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
