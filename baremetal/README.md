# RT Latency Benchmark — Bare-Metal OpenShift Deployment Guide

Deploy and measure real-time scheduling latency on a bare-metal OpenShift 4.21 cluster. The benchmark compares a **baseline** pod (standard Kubernetes scheduling) against a **tuned** pod (full RT kernel + CRI-O performance annotations) using a C control-loop simulator and a web dashboard.

> **One RT-tuned worker node is sufficient.** Both the baseline and tuned pods run on the same node — the difference comes from the pod-level tuning (RuntimeClass, CRI-O annotations, hugepages), not from different node configurations.

## Prerequisites

- OpenShift 4.21+ bare-metal cluster, operational and healthy
- `cluster-admin` privileges
- `oc` CLI installed locally
- At least **one worker node** to dedicate as `worker-cnf`
- The Node Tuning Operator is installed (ships by default since OCP 4.1)

## Architecture

```
┌─────────────────────────────────────────────────────────────────┐
│  worker-cnf node  (RT kernel, isolated CPUs, hugepages)         │
│                                                                 │
│  ┌──────────────────┐  ┌──────────────────┐  ┌──────────────┐  │
│  │ rt-sim-baseline  │  │ rt-sim-tuned     │  │ rt-dashboard │  │
│  │                  │  │                  │  │              │  │
│  │ QoS: Guaranteed  │  │ QoS: Guaranteed  │  │ Flask app    │  │
│  │ RuntimeClass: -  │  │ RuntimeClass:    │  │ triggers     │  │
│  │ No annotations   │  │ performance-     │  │ benchmarks   │  │
│  │ No hugepages     │  │ rt-latency-      │  │ via oc exec  │  │
│  │                  │  │ sensitive        │  │              │  │
│  │ Measures OS      │  │ CPU isolation    │  │ Shows charts │  │
│  │ scheduling       │  │ IRQ steering     │  │ & comparison │  │
│  │ jitter as-is     │  │ CFS quota off    │  │              │  │
│  │                  │  │ C-states off     │  │              │  │
│  │                  │  │ freq=performance │  │              │  │
│  │                  │  │ hugepages-1Gi    │  │              │  │
│  └──────────────────┘  └──────────────────┘  └──────┬───────┘  │
│                                                      │          │
└──────────────────────────────────────────────────────┼──────────┘
                                          HTTPS Route  │
                                                       ▼
                                                  Browser / User
```

The benchmark tool is `rt_sim` — a C program that runs a fixed-period loop using `clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME)` and measures the delta between the intended and actual wake-up time each iteration. It outputs JSON with statistics (avg, stddev, p50, p99, p99.9, max) and both chronological and sorted sample arrays.

## Step-by-Step Deployment

### Step 1 — Label the target worker node

Pick one (or more) bare-metal workers. The label creates a dedicated MachineConfigPool so that the RT kernel, hugepages, and kernel args only apply to this node — not to your entire cluster.

```bash
oc label node <your-baremetal-worker> node-role.kubernetes.io/worker-cnf=""
```

### Step 2 — Create the MachineConfigPool

```bash
oc apply -f manifests/01-mcp-worker-cnf.yaml
oc get mcp worker-cnf   # should appear with 1 node
```

### Step 3 — Apply the PerformanceProfile

This is the key resource. It tells the Node Tuning Operator to:
- Install the **RT kernel** (`kernel-rt`, PREEMPT_RT)
- **Reserve** CPUs 0–3 for OS housekeeping
- **Isolate** CPUs 4–31 for workload containers
- **Pre-allocate** 4 x 1 GiB hugepages at boot on NUMA node 0
- Set **NUMA topology policy** to `restricted`
- Inject **kernel boot parameters** that eliminate jitter sources

> **Adapt the CPU split** in `manifests/02-performance-profile.yaml` to match your hardware. Run `lscpu` on the target node to see NUMA boundaries and core count.

```bash
oc apply -f manifests/02-performance-profile.yaml
```

**This triggers a node reboot.** The node will install the RT kernel, apply kernel args, and reserve hugepages. Monitor progress:

```bash
oc get mcp worker-cnf -w
# Wait until UPDATED=True, UPDATING=False, DEGRADED=False
```

After the reboot, verify:

```bash
# RT kernel is active
oc debug node/<worker> -- chroot /host uname -r
# Expected: ...el9_6.x86_64+rt

# Hugepages allocated
oc get node <worker> -o jsonpath="{.status.allocatable.hugepages-1Gi}"
# Expected: 4Gi

# RuntimeClass auto-created by Node Tuning Operator
oc get runtimeclass performance-rt-latency-sensitive
# Expected: exists with handler "high-performance"

# THP disabled
oc debug node/<worker> -- chroot /host cat /sys/kernel/mm/transparent_hugepage/enabled
# Expected: always madvise [never]
```

### Step 4 — Apply the Tuned sysctl patch (optional but recommended)

Additional kernel tuning on top of the PerformanceProfile: scheduler granularity, NUMA auto-balancing off, network busy-poll, TCP fast-open.

```bash
oc apply -f manifests/03-tuned-patch.yaml
oc -n openshift-cluster-node-tuning-operator get profile
```

### Step 5 — Create the namespace and build the images

The benchmark uses OpenShift Binary Builds to build container images directly on the cluster — no external registry or `podman` needed.

```bash
# Create namespace, image streams, build configs, RBAC
oc apply -f manifests/04-namespace.yaml
oc apply -f manifests/05-build-sim.yaml
oc apply -f manifests/06-build-dashboard.yaml
oc apply -f manifests/09-sa-rbac.yaml

# Build the rt_sim C simulator
oc -n rt-bench start-build rt-sim \
  --from-dir=container/rt-sim/ \
  --follow

# Build the Flask dashboard
oc -n rt-bench start-build rt-dashboard \
  --from-dir=container/dashboard/ \
  --follow

# Verify both builds completed
oc -n rt-bench get builds
```

### Step 6 — Deploy the simulator pods and dashboard

```bash
# Baseline pod (no RT tuning)
oc apply -f manifests/07-baseline-sim.yaml

# Tuned pod (full RT stack)
oc apply -f manifests/08-tuned-sim.yaml

# Dashboard deployment + service + route
oc apply -f manifests/10-dashboard.yaml

# Wait for all pods to be Running
oc -n rt-bench get pods -w
```

### Step 7 — Verify the tuned pod

```bash
# QoS class must be Guaranteed
oc -n rt-bench get pod rt-sim-tuned -o jsonpath="{.status.qosClass}"

# CPUs are pinned (should show isolated cores, e.g. 4-5)
oc -n rt-bench exec rt-sim-tuned -- grep Cpus_allowed_list /proc/self/status

# Hugepages mounted
oc -n rt-bench exec rt-sim-tuned -- mount | grep hugetlbfs
```

### Step 8 — Open the dashboard

```bash
oc -n rt-bench get route rt-dashboard -o jsonpath='{.spec.host}'
```

Open the URL in a browser (HTTPS). The dashboard shows:

- **Live architecture diagram** with actual pod names, node names, kernel version, CPU count, hugepage allocation, CRI-O annotations, and RuntimeClass
- **Latency time-series chart** — per-iteration wake-up latency in chronological order
- **Jitter distribution chart** — sorted samples showing the tail distribution
- **KPI cards** — avg, p50, p99, p99.9, max, stddev
- **Baseline vs Tuned comparison table** — after running both profiles
- **Run history** — all past runs with key metrics
- **Glossary** — hover over any technical term for an explanation

Click **Run Baseline** and **Run Tuned** to execute benchmarks. Each run takes approximately `iterations × period_ms` (default: 200 × 50ms = 10s).

## What to Expect on Bare Metal

On a properly tuned bare-metal node, you should see a dramatic difference:

| Metric | Baseline (expected) | Tuned (expected) |
|---|---|---|
| Avg latency | 30–100 µs | 3–15 µs |
| p99 | 100–500 µs | 10–30 µs |
| Max | 500 µs – several ms | 20–50 µs |
| Jitter (StdDev) | 50–200 µs | 1–10 µs |

These numbers depend heavily on hardware, BIOS settings (disable Hyper-Threading, disable C-states in BIOS, disable Turbo Boost for consistency), and system load.

### Why virtualised tests showed no difference

During development we tested on a Hypershift-hosted cluster with KubeVirt VM workers on a ROSA management cluster. Results were inconclusive — baseline and tuned performed nearly identically:

| Metric | Baseline (VM) | Tuned (VM) |
|---|---|---|
| Avg | 62.2 µs | 59.8 µs |
| p99 | 71.6 µs | 73.6 µs |
| Max | 77.6 µs | 129.6 µs |
| Jitter | 5.5 µs | 8.5 µs |

**Root cause:** The hypervisor layer introduces ~60–130 µs of unpredictable scheduling noise that drowns out the few-microsecond improvement from RT tuning inside the guest. The VMs had no `dedicatedCpuPlacement` and no `isolateEmulatorThread`, so vCPUs were time-shared on the management cluster. The RT kernel and CRI-O tuning work correctly inside the VM, but they cannot compensate for host-side preemption.

**Bare metal removes this noise floor entirely**, which is why the tuned vs baseline difference becomes clearly visible.

## File Reference

```
baremetal/
├── README.md                          ← this file
├── container/
│   ├── rt-sim/
│   │   ├── rt_sim.c                   ← C control-loop simulator source
│   │   └── Containerfile              ← Multi-stage build (UBI 9)
│   └── dashboard/
│       ├── app.py                     ← Flask app with /api/run, /api/topology
│       ├── requirements.txt
│       ├── Containerfile
│       └── templates/
│           └── index.html             ← Dashboard UI (SVG diagram, charts, tooltips)
└── manifests/
    ├── 01-mcp-worker-cnf.yaml         ← MachineConfigPool
    ├── 02-performance-profile.yaml    ← RT kernel, CPU isolation, hugepages
    ├── 03-tuned-patch.yaml            ← Additional sysctl tuning
    ├── 04-namespace.yaml              ← rt-bench namespace
    ├── 05-build-sim.yaml              ← ImageStream + BuildConfig for rt_sim
    ├── 06-build-dashboard.yaml        ← ImageStream + BuildConfig for dashboard
    ├── 07-baseline-sim.yaml           ← Baseline simulator pod (no RT tuning)
    ├── 08-tuned-sim.yaml              ← Tuned simulator pod (full RT stack)
    ├── 09-sa-rbac.yaml                ← ServiceAccount + RBAC for dashboard
    └── 10-dashboard.yaml              ← Dashboard Deployment + Service + Route
```

## Key Concepts

| Term | Meaning |
|---|---|
| **RT Kernel** | PREEMPT_RT patched Linux kernel. Makes nearly all kernel code paths preemptible for deterministic scheduling. |
| **PerformanceProfile** | OpenShift CR that configures RT kernel, CPU isolation, hugepages, NUMA policy, and kernel boot args. |
| **RuntimeClass** | Auto-created by the Node Tuning Operator (`performance-<profile-name>`). Selects the CRI-O high-performance handler. |
| **CRI-O Annotations** | Pod-level annotations that instruct CRI-O to disable CPU load balancing, CPU quota, IRQ balancing, C-states, and lock frequency governor. |
| **Guaranteed QoS** | `requests == limits` for all resources. Required for CPU pinning via the static CPU manager. |
| **Hugepages** | Pre-allocated large memory pages (1 GiB) that eliminate TLB misses and page fault jitter. |
| **Jitter** | Standard deviation of wake-up latency across iterations. The primary metric for real-time determinism. |

## References

- [OCP 4.21 — Provisioning real-time and low latency workloads](https://docs.redhat.com/en/documentation/openshift_container_platform/4.21/html/scalability_and_performance/cnf-provisioning-low-latency-workloads)
- [OCP 4.21 — Tuning nodes for low latency with the performance profile](https://docs.redhat.com/en/documentation/openshift_container_platform/4.21/html/scalability_and_performance/cnf-tuning-low-latency-nodes-with-perf-profile)
- [OCP 4.21 — Node Tuning Operator](https://docs.redhat.com/en/documentation/openshift_container_platform/4.21/html/scalability_and_performance/using-node-tuning-operator)
- [OCP 4.21 — Optimizing memory management with huge pages](https://docs.redhat.com/en/documentation/openshift_container_platform/4.21/html/scalability_and_performance/what-huge-pages-do-and-how-they-are-consumed)
- [RHEL for Real Time 9 — Understanding real-time processes and threads](https://access.redhat.com/documentation/en-us/red_hat_enterprise_linux_for_real_time/9/html-single/understanding_rhel_for_real_time/index)
