# DRA & GPU-as-a-Service on OpenShift 4.22 + OpenShift AI 3.5

A client-ready demo of **GPU-as-a-Service** built on **Dynamic Resource Allocation (DRA)**,
the **Red Hat build of Kueue**, the **NVIDIA GPU Operator 26.7 (DRA mode)** and **OpenShift AI 3.5**.

At its center is the **GPUaaS Control Center**, a web app with four views:

- a live map of every GPU and MIG slice the DRA driver publishes
- a self-service portal where teams request GPUs **by capability**
- quota, cohort-borrowing and preemption meters per team
- a DRA explorer for DeviceClasses, ResourceClaims and ResourceSlices

A **presenter panel** walks you through ten storylines with a talk track and the equivalent `oc` commands.

The app runs in two modes with the same UI:

| Mode | Use it for | Needs |
|---|---|---|
| **Simulation** | Rehearsal, laptops, offline/pre-sales demos | Python 3.11+ |
| **Live** | The real thing, on OCP 4.22 with NVIDIA GPUs | The platform layer in `platform/` |

![overview](docs/img/overview.png)

---

## Quick start: simulation on your laptop (2 minutes)

```bash
make venv          # creates .venv with the app's dependencies
make run-sim       # http://localhost:8080
```

Open the **Presenter ▸** panel and pick a storyline.

## Catalog profiles

A profile holds the GPU tiers, quotas, tenants, storylines and simulated hardware: `app/config/profiles/<name>/`.

| Profile | Hardware | Use |
|---|---|---|
| `reference` (default) | 4× H100 + 2× H100 MIG `all-1g.10gb` + 4× L40S | Rich offline/pre-sales story |
| `l40s-4x` | 4 nodes × 1 L40S (AWS g6e.4xlarge) | The current sandbox cluster |

Select a profile with `PROFILE=<name>` for `make`, `install.sh` and `deploy.sh`.
`make generate` renders `platform/generated/<profile>/`.

## Quick start: live on OpenShift

```bash
oc login ...                                     # cluster-admin on OCP 4.22.x with NVIDIA GPU nodes
PROFILE=l40s-4x ./platform/install.sh all        # operators → GPU Operator (DRA) → DeviceClasses → Kueue → tenants → RHOAI
PROFILE=l40s-4x ./deploy/deploy.sh               # in-cluster build + Route protected by OpenShift OAuth
```

**A brand-new cluster.** `install.sh all` installs every operator the demo needs from OperatorHub:

| Operator | Channel (new subscriptions) | Why |
|---|---|---|
| cert-manager Operator for Red Hat OpenShift | package default | Required by the Red Hat build of Kueue (webhook certificates) |
| Node Feature Discovery | package default | Labels GPU nodes |
| NVIDIA GPU Operator | `v26.7` | DRA mode (GPUCluster + NVIDIADriver) |
| Red Hat build of Kueue | `stable-v1.5` | Quotas, cohorts, preemption, DRA deviceClassMappings |
| Red Hat build of JobSet | package default | Needed by Kueue's TrainJob integration (otherwise the Kueue controller crash-loops) |
| Red Hat OpenShift AI | `stable-3.5` | Dashboard, workbenches, hardware profiles |

It then creates the operands: NFD instance, GPUCluster/NVIDIADriver, JobSetOperator, the Kueue CR
`cluster` (only if missing), DataScienceCluster (only if missing), DeviceClasses, queues and tenants.
Override channels with `KUEUE_CHANNEL`, `RHOAI_CHANNEL`, `GPU_CHANNEL`, `JOBSET_CHANNEL`, etc.

What it does **not** do: provision GPU worker nodes (e.g. add a `g6e.*` MachineSet on AWS first) or
mirror catalogs for disconnected clusters.

**A cluster that already has GPU Operator / Kueue / RHOAI installed.** `install.sh` reuses existing
OperatorGroups and Subscriptions and never adds a second one. If Kueue is older than 1.4, it stops and
points you to a confirm-gated upgrade (the documented uninstall/reinstall, keeping CRs and queues):

```bash
./platform/upgrade-kueue.sh
```

`install.sh` is idempotent and runs in phases (`operators | gpu | dra | kueue | tenants | rhoai | verify`).
Read [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) first. It covers prerequisites and the
GA / Technology Preview status of every feature used.

**No GPUs?** `SIM=1 ./deploy/deploy.sh` deploys the Control Center in simulation mode on any OpenShift cluster.

---

## What the demo proves

| # | Storyline | Client takeaway |
|---|---|---|
| 1 | The GPU estate, as DRA sees it | GPUs and MIG slices are attribute-rich devices, not opaque counters |
| 2 | Request by capability → ResourceClaim lifecycle | No `nvidia.com/gpu` in the spec; claims exist only while work runs |
| 3 | Governed self-service tiers | Teams see and consume only what they're entitled to |
| 4 | Guaranteed quota + cohort borrowing | Idle GPUs never sit wasted; borrowing limits still hold |
| 5 | Lenders get their quota back | Guarantees are real; borrowed capacity is reclaimed on demand |
| 6 | Priority & preemption | Production never waits behind dev; evicted work re-queues itself |
| 7 | Gang scheduling | 4 GPUs or nothing, so no deadlocked half-started training |
| 8 | Prioritized lists, without Kueue | One portable spec ("prefer L40S, else any ≥40 GiB GPU"), and why quota still matters |
| 9 | OpenShift AI view | Same governance in the RHOAI dashboard (GPUaaS Infrastructure page, Kueue states) |
| 10 | Idle notebook holds a GPU | Allocation ≠ utilisation: a waiting job gets the GPU only when the idle notebook is culled |

**How to use the demo** (concepts, steps, expected results and talking points per storyline): [docs/DEMO-GUIDE.md](docs/DEMO-GUIDE.md).
Presenter timing sheet and recovery: [docs/RUNBOOK.md](docs/RUNBOOK.md).

---

## Repository layout

```
app/                         GPUaaS Control Center
  backend/                   FastAPI: main.py (API + scenarios), live.py (OpenShift), sim.py (simulator),
                             manifests.py (Job/ResourceClaimTemplate/DeviceClass builders), catalog.py
  static/                    Single-page UI (vanilla JS, no build step)
  config/profiles/<name>/    ← single source of truth per cluster profile:
    catalog.yaml             GPU tiers, DeviceClass CEL, tenants, quotas, sim hardware
    scenarios.yaml           Guided storylines (talk track, CLI, actions)
  tests/                     Scenario tests (simulator) + live-adapter tests (fake API objects)
  Containerfile
platform/                    Cluster layer, applied in order by install.sh
  00-operators/              Namespaces + JobSetOperator CR (Subscriptions are created by install.sh:
                             cert-manager, NFD, GPU Operator v26.7, Kueue 1.5, JobSet, RHOAI 3.5)
  01-gpu-operator-dra/       GPUCluster + NVIDIADriver (DRA mode), NFD instance, MIG notes
  03-kueue/                  Kueue CR 'cluster' for fresh clusters (never replaces an existing one)
  generated/<profile>/       Rendered from the profile catalog:
    02-dra/                  GPUaaS DeviceClasses
    03-kueue/                Kueue deviceClassMappings patch, ClusterQueues, PriorityClasses
    04-tenants/              Tenant projects, LocalQueues, ResourceClaimTemplates
    rbac-tenants.yaml        Control Center + persona RoleBindings
  05-rhoai/                  DSC (Kueue Unmanaged), dashboard flags (gpuaas, Kueue), hardware profiles
  99-optional-techpreview/   CustomNoUpgrade extras (extended-resource bridge, partitionable devices)
  generate.py                Renders platform/generated/<profile>/ from each profile catalog
  upgrade-kueue.sh           Confirm-gated Kueue 1.3/1.4 → 1.5 upgrade
deploy/                      Control Center deployment (OAuth proxy, least-privilege RBAC, binary build)
```

## Adapting it to the client's hardware

1. Copy a profile (`cp -r app/config/profiles/l40s-4x app/config/profiles/<client>`) and edit its `catalog.yaml`:
   - `deviceClasses[].cel`: match your GPU models. Run `oc get resourceslice -o yaml` to see the attributes.
   - `queues[].quota`: set each team's guaranteed and borrowable devices.
   - `simulation.nodes`: mirror the real cluster so rehearsals match the live run.
2. `make generate` re-renders the DeviceClasses, Kueue config, queues, namespaces and claim templates.
3. `make test`, then `PROFILE=<client> ./platform/install.sh dra kueue tenants` and `PROFILE=<client> ./deploy/deploy.sh`.

## Development

```bash
make test        # 17 tests: every storyline of both profiles against the simulator + live adapter vs fake API objects
make run-live    # run locally against your current kubeconfig context (add PROFILE=l40s-4x)
```
