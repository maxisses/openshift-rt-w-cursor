import json
import subprocess
import os
from datetime import datetime, timezone
from flask import Flask, render_template, request, jsonify

app = Flask(__name__)

NAMESPACE = os.environ.get("BENCH_NAMESPACE", "rt-bench")
BASELINE_POD = os.environ.get("BASELINE_POD", "rt-sim-baseline")
TUNED_POD = os.environ.get("TUNED_POD", "rt-sim-tuned")

runs = []


def oc_json(args):
    result = subprocess.run(
        ["oc"] + args, capture_output=True, text=True, timeout=15
    )
    if result.returncode != 0:
        return None
    return json.loads(result.stdout)


def exec_benchmark(pod_name, iterations, period_ms):
    cmd = [
        "oc", "exec", "-n", NAMESPACE, pod_name, "--",
        "rt_sim",
        "--iterations", str(iterations),
        "--period-ms", str(period_ms),
    ]
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
    if result.returncode != 0:
        raise RuntimeError(f"oc exec failed: {result.stderr}")
    return json.loads(result.stdout)


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/api/topology")
def api_topology():
    """Return live cluster topology: nodes, pods, annotations, resources."""
    nodes_raw = oc_json([
        "get", "nodes", "-o", "json"
    ])
    pods_raw = oc_json([
        "get", "pods", "-n", NAMESPACE,
        "-l", "app=rt-sim",
        "-o", "json"
    ])
    dashboard_raw = oc_json([
        "get", "pods", "-n", NAMESPACE,
        "-l", "app=rt-dashboard",
        "-o", "json"
    ])
    rc_raw = oc_json(["get", "runtimeclass", "-o", "json"])
    route_host = ""
    try:
        r = subprocess.run(
            ["oc", "get", "route", "rt-dashboard", "-n", NAMESPACE,
             "-o", "jsonpath={.spec.host}"],
            capture_output=True, text=True, timeout=10
        )
        route_host = r.stdout.strip()
    except Exception:
        pass

    nodes = []
    if nodes_raw:
        for n in nodes_raw.get("items", []):
            info = n.get("status", {}).get("nodeInfo", {})
            alloc = n.get("status", {}).get("allocatable", {})
            addrs = n.get("status", {}).get("addresses", [])
            ip = next((a["address"] for a in addrs if a["type"] == "InternalIP"), "")
            nodes.append({
                "name": n["metadata"]["name"],
                "kernel": info.get("kernelVersion", ""),
                "os_image": info.get("osImage", ""),
                "cpu": alloc.get("cpu", ""),
                "hugepages_2mi": alloc.get("hugepages-2Mi", "0"),
                "ip": ip,
                "rt": "+rt" in info.get("kernelVersion", ""),
            })

    sim_pods = []
    for src in [pods_raw, dashboard_raw]:
        if not src:
            continue
        for p in src.get("items", []):
            meta = p["metadata"]
            spec = p["spec"]
            status = p.get("status", {})
            c0 = spec.get("containers", [{}])[0]
            res = c0.get("resources", {})
            annots = {
                k: v for k, v in meta.get("annotations", {}).items()
                if "crio.io" in k
            }
            sim_pods.append({
                "name": meta["name"],
                "namespace": meta["namespace"],
                "node": spec.get("nodeName", ""),
                "ip": status.get("podIP", ""),
                "phase": status.get("phase", ""),
                "profile": meta.get("labels", {}).get("profile", "dashboard"),
                "runtimeClass": spec.get("runtimeClassName", ""),
                "annotations": annots,
                "requests": res.get("requests", {}),
                "limits": res.get("limits", {}),
                "qos": status.get("qosClass", ""),
            })

    runtime_classes = []
    if rc_raw:
        for rc in rc_raw.get("items", []):
            runtime_classes.append({
                "name": rc["metadata"]["name"],
                "handler": rc.get("handler", ""),
            })

    return jsonify({
        "nodes": nodes,
        "pods": sim_pods,
        "runtimeClasses": runtime_classes,
        "route": route_host,
        "namespace": NAMESPACE,
        "benchmark_tool": "rt_sim",
        "benchmark_desc": "C control-loop simulator using clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME)",
    })


@app.route("/api/run", methods=["POST"])
def api_run():
    profile = request.json.get("profile", "baseline")
    iterations = int(request.json.get("iterations", 200))
    period_ms = int(request.json.get("period_ms", 50))

    pod = BASELINE_POD if profile == "baseline" else TUNED_POD

    try:
        data = exec_benchmark(pod, iterations, period_ms)
    except Exception as e:
        return jsonify({"error": str(e)}), 500

    run = {
        "id": len(runs) + 1,
        "profile": profile,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "config": {"iterations": iterations, "period_ms": period_ms},
        "results": data,
    }
    runs.append(run)
    return jsonify(run)


@app.route("/api/runs")
def api_runs():
    return jsonify(runs)


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=8080)
