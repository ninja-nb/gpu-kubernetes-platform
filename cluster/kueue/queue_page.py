#!/usr/bin/env python3
"""Read-only page of Kueue queues, workloads, and jobs. Bind on every interface."""

import html
import subprocess
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

LISTEN = ("0.0.0.0", 9411)
KUBECTL = (
    "sudo",
    "/var/lib/rancher/rke2/bin/kubectl",
    "--kubeconfig",
    "/etc/rancher/rke2/rke2.yaml",
)
SECTIONS = (
    ("Cluster queues", [*KUBECTL, "get", "clusterqueues", "-o", "wide"]),
    ("Workloads", [*KUBECTL, "get", "workloads", "-A", "-o", "wide"]),
    ("Jobs", [*KUBECTL, "get", "jobs", "-A", "-o", "wide"]),
    (
        "Slurm nodes",
        [*KUBECTL, "-n", "slurm", "exec", "slurm-controller-0", "-c", "slurmctld", "--", "sinfo", "-N", "-o", "%N %P %T %G"],
    ),
    (
        "Slurm jobs",
        [*KUBECTL, "-n", "slurm", "exec", "slurm-controller-0", "-c", "slurmctld", "--", "squeue", "-o", "%.8i %.10P %.12j %.8u %.2t %.10M %R %b"],
    ),
)


def section(title, command):
    try:
        result = subprocess.run(command, text=True, capture_output=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired) as exc:
        text = str(exc)
    else:
        text = (result.stdout or "") + (result.stderr or "")
        if not text.strip():
            text = "(empty)"
    return "<h2>%s</h2><pre>%s</pre>" % (html.escape(title), html.escape(text.rstrip()))


def page():
    body = "".join(section(title, command) for title, command in SECTIONS)
    return """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta http-equiv="refresh" content="5">
<title>Queue details</title>
<style>
  body { margin: 0; font: 15px/1.4 ui-monospace, monospace; background: #101114; color: #f4f4f5; }
  main { max-width: 1100px; margin: 0 auto; padding: 24px 20px 48px; }
  h1 { font: 600 13px/1.2 ui-sans-serif, system-ui, sans-serif; letter-spacing: 0.08em; text-transform: uppercase; color: #a1a1aa; }
  h2 { font: 600 16px/1.2 ui-sans-serif, system-ui, sans-serif; margin: 28px 0 8px; }
  pre { margin: 0; padding: 14px 16px; background: #1b1c21; border-radius: 12px; overflow: auto; white-space: pre; }
</style>
</head>
<body>
<main>
  <h1>Queues and Slurm, refreshed every 5 seconds</h1>
  %s
</main>
</body>
</html>
""" % body


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path not in ("/", "/index.html"):
            self.send_error(404)
            return
        raw = page().encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, fmt, *args):
        return


def main():
    server = ThreadingHTTPServer(LISTEN, Handler)
    print("queue page http://0.0.0.0:9411", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
