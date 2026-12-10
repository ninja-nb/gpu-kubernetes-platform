#!/usr/bin/env python3
"""Local page of GPU use, idle count, and recent utilization. Bind to localhost only."""

import json
import re
import subprocess
import threading
import time
import urllib.request
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

LISTEN = ("127.0.0.1", 9410)
K3S = "/usr/local/bin/k3s"
SAMPLE = re.compile(r"^([A-Za-z0-9_]+)\{([^}]*)\}\s+(\S+)")
WANTED = {
    "DCGM_FI_DEV_GPU_UTIL_RATIO",
    "DCGM_FI_DEV_FB_USED_BYTES",
    "DCGM_FI_DEV_FB_CAPACITY_BYTES",
    "DCGM_FI_DEV_GPU_TEMP_CELSIUS",
}
HISTORY = deque(maxlen=180)
STATE = {"gpus": [], "error": "waiting for the first sample"}
LOCK = threading.Lock()


def exporter_url():
    ip = subprocess.check_output(
        [
            K3S,
            "kubectl",
            "-n",
            "gpu-operator",
            "get",
            "pods",
            "-l",
            "app=nvidia-dcgm-exporter",
            "-o",
            "jsonpath={.items[0].status.podIP}",
        ],
        text=True,
    ).strip()
    if not ip:
        raise RuntimeError("dcgm exporter pod has no IP")
    return "http://%s:9400/metrics" % ip


def parse_metrics(text):
    gpus = {}
    for line in text.splitlines():
        match = SAMPLE.match(line)
        if not match or match.group(1) not in WANTED:
            continue
        labels = {}
        for item in match.group(2).split(","):
            key, value = item.split("=", 1)
            labels[key] = value.strip().strip('"')
        key = labels.get("UUID", labels.get("gpu", "0"))
        gpu = gpus.setdefault(
            key,
            {
                "model": labels.get("modelName", "GPU"),
                "driver": labels.get("DCGM_FI_SYSTEM_DRIVER_VERSION", ""),
                "namespace": "",
                "pod": "",
                "util": None,
                "memoryUsed": None,
                "memoryTotal": None,
                "temperature": None,
            },
        )
        if labels.get("pod"):
            gpu["namespace"] = labels.get("namespace", "")
            gpu["pod"] = labels["pod"]
        value = float(match.group(3))
        name = match.group(1)
        if name == "DCGM_FI_DEV_GPU_UTIL_RATIO":
            gpu["util"] = round(value * 100, 1)
        elif name == "DCGM_FI_DEV_FB_USED_BYTES":
            gpu["memoryUsed"] = int(value)
        elif name == "DCGM_FI_DEV_FB_CAPACITY_BYTES":
            gpu["memoryTotal"] = int(value)
        elif name == "DCGM_FI_DEV_GPU_TEMP_CELSIUS":
            gpu["temperature"] = round(value, 1)
    for gpu in gpus.values():
        memory = gpu["memoryUsed"] or 0
        util = gpu["util"] or 0
        gpu["inUse"] = bool(gpu["pod"]) or util >= 1 or memory > 64 * 1024 * 1024
    return list(gpus.values())


def snapshot():
    url = exporter_url()
    with urllib.request.urlopen(url, timeout=3) as response:
        return parse_metrics(response.read().decode("utf-8"))


def sample_loop():
    while True:
        try:
            gpus = snapshot()
            used = sum(1 for gpu in gpus if gpu["inUse"])
            utils = [gpu["util"] for gpu in gpus if gpu["util"] is not None]
            point = {
                "t": int(time.time() * 1000),
                "used": used,
                "idle": len(gpus) - used,
                "util": round(sum(utils) / len(utils), 1) if utils else 0,
            }
            with LOCK:
                STATE["gpus"] = gpus
                STATE["error"] = ""
                HISTORY.append(point)
        except Exception as exc:
            with LOCK:
                STATE["error"] = str(exc)
        time.sleep(2)


def payload():
    with LOCK:
        gpus = list(STATE["gpus"])
        error = STATE["error"]
        history = list(HISTORY)
    used = sum(1 for gpu in gpus if gpu.get("inUse"))
    body = {
        "gpus": gpus,
        "used": used,
        "idle": len(gpus) - used,
        "total": len(gpus),
        "history": history,
    }
    if error:
        body["error"] = error
    return body


PAGE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>GPU use</title>
<style>
  :root { color-scheme: dark; }
  body { margin: 0; font: 16px/1.4 ui-sans-serif, system-ui, sans-serif; background: #101114; color: #f4f4f5; }
  main { max-width: 880px; margin: 0 auto; padding: 28px 20px 48px; }
  h1 { font-size: 13px; letter-spacing: 0.08em; text-transform: uppercase; color: #a1a1aa; margin: 0 0 16px; }
  .counts { display: grid; grid-template-columns: 1fr 1fr 1fr; gap: 12px; }
  .card { background: #1b1c21; border-radius: 12px; padding: 16px 18px; }
  .label { color: #a1a1aa; font-size: 13px; }
  .value { font-size: 56px; font-weight: 680; line-height: 1.1; margin-top: 4px; }
  .used { color: #86efac; }
  .idle { color: #93c5fd; }
  svg { width: 100%; height: 180px; display: block; margin-top: 8px; }
  .axis { fill: #a1a1aa; font-size: 12px; }
  table { width: 100%; border-collapse: collapse; margin-top: 12px; }
  th, td { text-align: left; padding: 8px 0; border-bottom: 1px solid #2a2b31; }
  th { color: #a1a1aa; font-weight: 500; font-size: 13px; }
  .error { color: #fca5a5; min-height: 1.2em; }
</style>
</head>
<body>
<main>
  <h1>GPUs</h1>
  <div class="counts">
    <section class="card"><div class="label">In use</div><div class="value used" id="used">—</div></section>
    <section class="card"><div class="label">Idle</div><div class="value idle" id="idle">—</div></section>
    <section class="card"><div class="label">Total</div><div class="value" id="total">—</div></section>
  </div>
  <section class="card" style="margin-top: 12px">
    <div class="label">Utilization, last 6 minutes</div>
    <svg id="chart" viewBox="0 0 600 180" role="img" aria-label="GPU utilization"></svg>
  </section>
  <section class="card" style="margin-top: 12px">
    <div class="label">Each GPU</div>
    <table>
      <thead><tr><th>GPU</th><th>State</th><th>Util</th><th>Memory</th><th>Job</th></tr></thead>
      <tbody id="rows"></tbody>
    </table>
  </section>
  <p class="error" id="error"></p>
</main>
<script>
function gib(bytes) {
  if (bytes == null) return "—";
  return (bytes / 1024 / 1024 / 1024).toFixed(1) + " GiB";
}
function draw(history) {
  const svg = document.getElementById("chart");
  const width = 600, height = 180, left = 36, right = 8, top = 12, bottom = 22;
  const plotW = width - left - right, plotH = height - top - bottom;
  const points = history.slice(-180);
  if (!points.length) { svg.innerHTML = ""; return; }
  const step = points.length === 1 ? plotW : plotW / (points.length - 1);
  const coords = points.map((point, i) => [left + i * step, top + plotH - (plotH * Math.max(0, Math.min(100, point.util)) / 100)]);
  const line = coords.map((pair, i) => (i ? "L" : "M") + pair[0].toFixed(1) + " " + pair[1].toFixed(1)).join(" ");
  const area = line + " L" + coords[coords.length - 1][0].toFixed(1) + " " + (top + plotH) + " L" + coords[0][0].toFixed(1) + " " + (top + plotH) + " Z";
  const grid = [0, 50, 100].map(mark => {
    const y = top + plotH - (plotH * mark / 100);
    return '<line x1="'+left+'" y1="'+y+'" x2="'+(width-right)+'" y2="'+y+'" stroke="#2a2b31"/>' +
      '<text class="axis" x="4" y="'+(y+4)+'">'+mark+'%</text>';
  }).join("");
  svg.innerHTML = grid + '<path d="'+area+'" fill="rgba(134,239,172,0.18)"/>' + '<path d="'+line+'" fill="none" stroke="#86efac" stroke-width="2"/>';
}
async function tick() {
  try {
    const response = await fetch("/api/gpu");
    const body = await response.json();
    document.getElementById("used").textContent = body.used;
    document.getElementById("idle").textContent = body.idle;
    document.getElementById("total").textContent = body.total;
    draw(body.history || []);
    document.getElementById("rows").innerHTML = (body.gpus || []).map(gpu => {
      const job = gpu.pod ? gpu.namespace + "/" + gpu.pod : "—";
      const memory = gib(gpu.memoryUsed) + " / " + gib(gpu.memoryTotal);
      return "<tr><td>" + gpu.model + "</td><td>" + (gpu.inUse ? "In use" : "Idle") + "</td><td>" +
        (gpu.util == null ? "—" : gpu.util + "%") + "</td><td>" + memory + "</td><td>" + job + "</td></tr>";
    }).join("");
    document.getElementById("error").textContent = body.error || "";
  } catch (err) {
    document.getElementById("error").textContent = String(err.message || err);
  }
}
tick();
setInterval(tick, 2000);
</script>
</body>
</html>
"""


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path == "/api/gpu":
            raw = json.dumps(payload()).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            return
        if path not in ("/", "/index.html"):
            self.send_error(404)
            return
        body = PAGE.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt, *args):
        return


def main():
    threading.Thread(target=sample_loop, daemon=True).start()
    server = ThreadingHTTPServer(LISTEN, Handler)
    print("gpu page http://127.0.0.1:9410", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
