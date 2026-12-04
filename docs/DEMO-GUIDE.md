# GPUaaS on OpenShift: Demo Guide

How to run the demo, what each storyline proves, and what to say.

- **Audience:** solution architects and presenters showing GPU-as-a-Service on OpenShift 4.22 + OpenShift AI 3.5.
- **Companion docs:** [RUNBOOK.md](RUNBOOK.md) (30-minute timing sheet and recovery) and [ARCHITECTURE.md](ARCHITECTURE.md) (stack, support status, GA vs Technology Preview).

Expected results are given for both catalog profiles:

- **`l40s-4x`**: the live sandbox cluster, 4 nodes × 1 NVIDIA L40S.
- **`reference`**: the richer offline story, with H100, H100 MIG slices and L40S.

---

## Contents

1. [The story in one minute](#1-the-story-in-one-minute)
2. [Key concepts](#2-key-concepts)
3. [Before you start](#3-before-you-start)
4. [A tour of the Control Center](#4-a-tour-of-the-control-center)
5. [Running a storyline](#5-running-a-storyline)
6. [The storylines](#6-the-storylines)
   1. [The GPU estate, as DRA sees it](#scenario-1--the-gpu-estate-as-dra-sees-it)
   2. [Request by capability → ResourceClaim lifecycle](#scenario-2--request-by-capability--resourceclaim-lifecycle)
   3. [Governed self-service tiers](#scenario-3--governed-self-service-tiers)
   4. [Guaranteed quota + cohort borrowing](#scenario-4--guaranteed-quota--cohort-borrowing)
   5. [Lenders get their quota back (reclaim)](#scenario-5--lenders-get-their-quota-back-reclaim)
   6. [Priority & preemption](#scenario-6--priority--preemption)
   7. [Gang scheduling for distributed training](#scenario-7--gang-scheduling-for-distributed-training)
   8. [Portability with prioritized lists (no Kueue)](#scenario-8--portability-with-prioritized-lists-no-kueue)
   9. [OpenShift AI: the data-scientist view](#scenario-9--openshift-ai-the-data-scientist-view)
   10. [Idle notebook holds a GPU](#scenario-10--idle-notebook-holds-a-gpu)
7. [Free-form demo: the self-service portal](#7-free-form-demo-the-self-service-portal)
8. [Closing the demo](#8-closing-the-demo)
9. [Objection handling](#9-objection-handling)
10. [Glossary](#10-glossary)

---

## 1. The story in one minute

> *"GPUs are your most expensive infrastructure, and today most of them are allocated by ticket,
> held by whoever got there first, and idle a large part of the time. GPU-as-a-Service on OpenShift
> turns that estate into a governed, self-service utility. Teams ask for GPUs by **capability**,
> get them in seconds within a **guaranteed budget**, borrow idle capacity from other teams, and
> give it back automatically when the owner needs it. Production always wins over experiments.
> Distributed training never deadlocks. Every allocation is auditable."*

Three building blocks deliver this, and the demo shows each in action:

| Layer | Answers the question | Product |
|---|---|---|
| **Dynamic Resource Allocation (DRA)** | *Which* device should this workload get? | OpenShift 4.22 (`resource.k8s.io/v1`) + NVIDIA GPU Operator 26.7 DRA driver |
| **Kueue** | *Who* may use how much, and in *what order*? | Red Hat build of Kueue 1.5 |
| **OpenShift AI** | How do data scientists consume it? | Red Hat OpenShift AI 3.5 |

---

## 2. Key concepts

Know these before presenting. Each storyline builds on them.

### DRA objects

| Object | Who creates it | What it is | In this demo |
|---|---|---|---|
| **ResourceSlice** | NVIDIA DRA driver, per node | The inventory: every GPU (or MIG slice) on the node, with attributes such as `productName`, `memory`, `architecture`, `cudaComputeCapability` and `driverVersion` | One slice per L40S node |
| **DeviceClass** | Platform team | A named **capability**, written as a CEL expression over device attributes | `gpuaas-l40s`, `gpuaas-large-memory`, `gpuaas-h100` |
| **ResourceClaimTemplate** | Platform team, per tenant namespace | A request recipe: "one device from class X" | One per offering the team is entitled to |
| **ResourceClaim** | Kubernetes, automatically, one per pod | The actual allocation: *this* pod holds *this* device on *this* node | Appears at schedule time and disappears when the pod ends |

> **The one-line difference from the classic model:** a classic pod says
> `nvidia.com/gpu: 1`, an opaque counter. A DRA pod says *"one device matching
> `gpuaas-large-memory`"*: any GPU with ≥ 40 GiB and compute capability ≥ 8.9.
> The scheduler picks the device and the claim records which one.

### Kueue objects

| Object | What it is | In this demo |
|---|---|---|
| **ClusterQueue** | A team's GPU budget: a guaranteed **nominal quota**, an optional **borrowing limit**, and a preemption policy | `inference-cq`, `ds-cq`, `research-cq`, `training-cq` |
| **Cohort** | A group of ClusterQueues that lend unused quota to each other | `gpuaas-dra-cohort` |
| **LocalQueue** | The namespace-level entry point users submit to | `gpu-queue` in each team project |
| **Workload** | Kueue's view of a submitted Job: Pending, Admitted, Evicted or Finished | One per Job |
| **deviceClassMappings** (Tech Preview) | Tells Kueue that each device of class X counts as 1 unit of quota resource Y | `gpuaas-l40s` and `gpuaas-large-memory` both count as `nvidia.com/gpu-l40s` |
| **PriorityClass** | Business priority of a workload | `gpuaas-production` (1000), `gpuaas-standard` (500), `gpuaas-dev` (100) |

### The quota model (`l40s-4x`)

| Team (ClusterQueue) | Guaranteed | Can borrow up to | Preemption |
|---|---|---|---|
| Inference (`inference-cq`), Alice | 1 GPU | 0 (strict production budget) | Lower priority in own queue |
| Data Science (`ds-cq`), Bob | 1 GPU | Unlimited (cohort capacity) | Lower priority + reclaim |
| Research (`research-cq`), Charlie | 1 GPU | 2 | Lower priority + reclaim |
| Training (`training-cq`), Diana | 1 GPU | 3 (enough for a 4-GPU gang) | Lower priority + reclaim |
| DRA Sandbox (`dra-sandbox`) | *not Kueue-managed* | – | – |
| **Physical** | **4× L40S** = sum of guarantees | | |

The `reference` profile has the same structure across 22 devices: 4 H100, 14 MIG `1g.10gb` slices and 4 L40S.

### Request flow

```
Portal ──► Job (queue label + priority + resourceClaims → template)
             │
             ▼
          Kueue: fits the team's quota? borrow from cohort? preempt someone?
             │ admit
             ▼
          kube-scheduler + DRA: find a device matching the DeviceClass CEL,
                                create the ResourceClaim, bind the pod to that node
             │
             ▼
          NVIDIA DRA kubelet plugin injects the GPU (CDI) ──► nvidia-smi sees exactly 1 GPU
             │ pod ends
             ▼
          ResourceClaim deleted ──► device back in the pool, quota released
```

---

## 3. Before you start

### Access

| What | Where |
|---|---|
| Control Center | `https://gpuaas-control-center-gpuaas-control-center.apps.<cluster-domain>`. Log in with OpenShift credentials. |
| OpenShift AI dashboard | `https://data-science-gateway.apps.<cluster-domain>` (or the `rhods-dashboard` route in `redhat-ods-applications`; also in the console app launcher) |
| CLI | `oc login` as a cluster admin, for the optional CLI moments |

Offline or rehearsal: `make venv && PROFILE=l40s-4x make run-sim`, then open http://localhost:8080. It has the same UI and storylines against a built-in simulator. The badge reads **◐ SIMULATION**.

### Pre-flight checklist (10 minutes before)

1. **Control Center header:** **● LIVE · OpenShift 4.22.22 · OpenShift AI 3.5**.
2. **Overview:** 4 GPU tiles, all with a **dashed outline** (free).
3. **Quotas & Queues:** 4 cards, no red "ClusterQueue not found" message.
4. Press **Reset demo**. This deletes leftover demo jobs.
5. **Warm the image.** Run storyline 2 once so each node has the CUDA image cached, then reset. First-time pulls add 30–60 s.
6. Arrange browser tabs:
   1. Control Center
   2. OpenShift AI dashboard → *Observe & monitor → Infrastructure*
   3. A terminal (optional)
7. Put the Control Center in full screen and zoom to 110–125% for projectors.

---

## 4. A tour of the Control Center

```
┌ header: mode badge · cluster · OCP / RHOAI versions ·········· [Presenter ▸] [Reset demo] ┐
├ tabs: Overview | Self-Service Portal | Quotas & Queues | DRA Explorer ─────────────────────┤
│                                                           │ Presenter panel                │
│   main view                                               │  • Guided demo (storylines)    │
│                                                           │  • Live events                 │
└───────────────────────────────────────────────────────────┴────────────────────────────────┘
```

| View | What it shows | Use it to say |
|---|---|---|
| **Overview** | KPI tiles (DRA devices, allocated, live claims, queued, borrowed) and a node map. Each GPU is a tile coloured by the team holding it; dashed means free. In `reference`, MIG slices appear as small tiles under their parent GPU. Hover for device attributes. | "This is the estate as the scheduler sees it." |
| **Self-Service Portal** | A team picker (personas Alice, Bob, Charlie, Diana), offering cards (locked if not entitled, with a live count of free matching devices), a request form (workers, priority, duration, name), **View YAML**, and the team's workloads with status and reason | "This is the developer experience: no tickets, no YAML." |
| **Quotas & Queues** | One card per team. Each meter shows a solid segment (own quota in use), a hatched segment (borrowed), a white marker (guaranteed quota) and the borrowing limit. Below: all workloads. | "This is the governance layer." |
| **DRA Explorer** | DeviceClasses with their CEL, live ResourceClaims (device and node), and the full ResourceSlice inventory | "This is the audit trail." |
| **Presenter → Guided demo** | Storyline list. Per step: title, a **SAY** box (talk track), **▶ Run step**, **Show view**, and a **CLI equivalent** | Your script |
| **Presenter → Live events** | Admissions, claim allocations and deletions, preemptions, pending reasons | "Watch the platform make decisions." |

**Colour key:**

- Each team has a fixed colour: Inference blue, Data Science orange, Research teal, Training amber, Sandbox pink.
- Status pills: **✓ Admitted** green, **⏳ Pending** amber, **↺ n** = evicted n times, **■ Finished** grey.

---

## 5. Running a storyline

1. Click **Presenter ▸** if the panel is hidden, then pick a storyline.
2. Read the step title and the **SAY** text. Paraphrase it; don't read it verbatim.
3. Click **▶ Run step**. The app switches to the right view and team, and executes the actions. The panel lists what it submitted.
4. Point at the expected result. Each scenario below says where to look.
5. Use **›** for the next step and **‹** to go back. **Show view** re-opens the step's view if you navigated away.
6. Press **Reset demo** before starting a different storyline. Most storylines also reset in their first step.

> Live mode: allow 5–15 s between **Run step** and pods starting, for admission, scheduling and
> container start. Talk through that gap; it is part of the story ("this is the platform deciding").

---

## 6. The storylines

Each storyline below has the same sections:

- **Concepts**
- **Steps and expected result**
- **Under the hood** (the Kubernetes objects involved)
- **Talking points**
- **Likely questions**

---

### Scenario 1 · The GPU estate, as DRA sees it

**Tagline:** *Every GPU is a first-class, attribute-rich device.* · ~3 min

**Concepts showcased**
- ResourceSlices published by the NVIDIA DRA driver (GPU Operator 26.7 in DRA mode: `GPUCluster` + `NVIDIADriver`)
- Device attributes as scheduling inputs
- DeviceClasses as capability policy written in CEL

**Steps**

| Step | Do | Expected result |
|---|---|---|
| 1 · Devices published by the NVIDIA DRA driver | **▶ Run step** (resets the demo), stay on **Overview** | 4 nodes × 1 L40S tile, all free. KPI: 4 DRA devices. Hover a tile: `NVIDIA L40S`, `46068Mi`, `Ada Lovelace`, `8.9.0`. *(reference: 22 devices, MIG slices grouped under GPUs.)* |
| 2 · DeviceClasses = capability, written as policy | Next → **DRA Explorer** | Left card: `gpuaas-l40s` (product name contains "l40s"), `gpuaas-large-memory` (memory ≥ 40Gi **and** compute capability > 8.8), `gpuaas-h100`, plus NVIDIA's own classes |

**Under the hood**

```bash
oc get resourceslices
oc get resourceslice -o yaml | grep -A12 'attributes:'
oc get deviceclass gpuaas-large-memory -o yaml
```

**Talking points**
- "Before DRA, Kubernetes knew a node had *'1 nvidia.com/gpu'*: an opaque integer. Now it knows *which* GPU, how much memory, which architecture, which CUDA capability and which driver."
- "The platform team turns those facts into **policy**: a DeviceClass is a named capability. Developers never see node names or device IDs."
- "`gpuaas-large-memory` doesn't mention a GPU model at all. It says *'≥ 40 GiB and Ada or newer'*. Buy H100s next year and the same class matches them, with no change to workloads."
- "The GPU Operator 26.7 runs in a new DRA mode on OpenShift 4.22. The driver, the DRA plugin and DCGM monitoring are still managed by the operator."

**Likely questions**
- *"Where do the attributes come from?"* The NVIDIA DRA driver queries each GPU through NVML and publishes the results in the ResourceSlice.
- *"Can I write my own classes?"* Yes. They are plain Kubernetes objects with CEL expressions.

---

### Scenario 2 · Request by capability → ResourceClaim lifecycle

**Tagline:** *Claims are created at schedule time and released the moment work ends.* · ~3 min

**Concepts showcased**
- ResourceClaimTemplate in the pod spec instead of `nvidia.com/gpu`
- Automatic ResourceClaim creation, allocation to a specific device, and deletion on completion
- An allocation audit trail (who holds which device, where)

**Steps**

| Step | Do | Expected result |
|---|---|---|
| 1 · Alice requests one Standard GPU from the portal | **▶ Run step** → **Self-Service Portal** (Inference Team). Optionally click **View YAML** first. | The YAML has `resourceClaims: … resourceClaimTemplateName: gpuaas-l40s` and **no `nvidia.com/gpu`**. Job `alice-chatbot` goes **✓ Admitted**, one tile turns **blue**, and Live events show `ResourceClaimAllocated`. |
| 2 · Inspect the allocation | Next → **DRA Explorer** | One claim row: claim name, pod, `gpuaas-l40s`, `gpu-0` on a specific node. About 45 s after the pod starts, the row disappears and the tile is free again (`ResourceClaimDeleted` event). |

**Under the hood**

```bash
oc get resourceclaimtemplate -n inference-team-project
oc get resourceclaim -n inference-team-project -w
oc describe resourceclaim -n inference-team-project
oc logs -n inference-team-project -l gpuaas.demo/managed=true   # nvidia-smi: exactly one L40S
```

**Talking points**
- "The developer asked for a *capability*: 'Standard tier'. Kubernetes turned that into a claim and bound it to one physical device, which you can see right here."
- "The claim lives exactly as long as the pod. When the job ends, the GPU goes back to the pool **instantly**. No idle reservations held overnight, no admin cleanup."
- "Inside the container, `nvidia-smi` sees exactly one GPU, injected by the DRA driver. Isolation is unchanged."
- "Every allocation is a Kubernetes object, so who held which GPU, when and where is auditable with the tooling you already have."

**Likely questions**
- *"Is this slower than the device plugin?"* Allocation happens during scheduling. In the demo, pods start in seconds.
- *"Can several pods share one claim?"* Yes. A standalone ResourceClaim (instead of a template) can be shared by pods, for example a model server and a sidecar.

---

### Scenario 3 · Governed self-service tiers

**Tagline:** *Users only see, and can only consume, what they're entitled to.* · ~2 min

**Concepts showcased**
- Per-team entitlements: offerings are ResourceClaimTemplates present only in entitled namespaces
- Enforcement at two layers: the portal, and Kueue (a ClusterQueue only covers the resources it lists)
- Self-service without over-consumption

**Steps**

| Step | Do | Expected result |
|---|---|---|
| 1 · Each team sees its own catalog | **▶ Run step** → Portal (Research Team) | `l40s-4x`: Research sees **Portable** only; **Standard · L40S** and **Flex** show 🔒 *not entitled*. *(reference: Premium H100 is locked for Research.)* Click other personas to compare catalogs. |
| 2 · Try to consume a tier you're not entitled to | **▶ Run step** | The panel shows *"Refused as expected: tenant research is not entitled to offering …"*. Nothing is created on the cluster. |

**Under the hood**

```bash
oc get resourceclaimtemplate -n research-team-project      # only the entitled templates exist
oc get clusterqueue research-cq -o yaml | grep -A12 resourceGroups
```

**Talking points**
- "Self-service doesn't mean a free-for-all. Each team's catalog is policy: Research gets capability-based GPUs and Inference gets the production tier."
- "There's no ticket to raise and no approval to wait for. Users simply can't select what they're not entitled to."
- "Defence in depth: even a hand-written YAML is held back. The team's queue only admits what its quota covers."
- *(reference profile)* "Scarce H100s are reserved for the teams that need them. Research can't consume one by accident."

---

### Scenario 4 · Guaranteed quota + cohort borrowing

**Tagline:** *Idle GPUs never sit wasted; limits still hold.* · ~4 min

**Concepts showcased**
- **Nominal quota**: a guaranteed per-team budget, counted per DRA device through `deviceClassMappings`
- **Cohort borrowing**: unused quota from other teams is lent automatically
- **Borrowing limit**: a cap on how much a team may borrow
- **Queueing, not failing**: over-limit work waits with a reason

**Steps**

| Step | Do | Expected result (`l40s-4x`) |
|---|---|---|
| 1 · Research submits 3 jobs against a quota of 1 | **▶ Run step** → **Quotas & Queues** | `charlie-exp-1..3` all **✓ Admitted**. The research meter reads **`3 / 1 (+2 borrowed)`**: a solid segment up to the white marker, then a **hatched** segment. Overview: 3 teal tiles. |
| 2 · Borrowing is capped by policy | **▶ Run step** | `charlie-more` stays **⏳ Pending** even though **1 GPU is free**. Reason (live): *"insufficient unused quota for nvidia.com/gpu-l40s …"*; simulator: *"exceeds borrowingLimit (2)"*. |

*(reference: 8 MIG jobs on a quota of 4 are all admitted with 4 borrowed; 3 more give 2 admitted and 1 waiting.)*

**Under the hood**

```bash
oc get clusterqueue -o wide
oc get workloads -n research-team-project
oc get kueues.kueue.openshift.io cluster -o jsonpath='{.spec.config.resources}'   # the DRA → quota mapping
```

**Talking points**
- "Every team has a **guarantee**: one GPU each, and nobody can take it away."
- "Research needed more than its share and the other teams were idle, so Kueue **lent** them the idle GPUs automatically. Utilisation went up and nobody had to coordinate."
- "But borrowing has limits. Research may borrow at most two, and the fourth job **waits**. It isn't rejected or failed. It starts the moment policy allows."
- "That last free GPU is deliberately kept available for the other teams. Policy, not luck, decides who gets it."
- "Kueue charges quota per **DRA device**: each allocated L40S counts as one `nvidia.com/gpu-l40s`. That mapping is the bridge between DRA and quota. It is Technology Preview in 4.22."

**Likely questions**
- *"Can quota be in GPU memory instead of devices?"* Yes. Counter-based quota (charging `gpu.memory`) is available with partitionable devices, which are Technology Preview with a non-upgradeable feature set in 4.22.
- *"Fair sharing?"* Kueue supports weighted fair sharing across a cohort (`preemptionPolicy: FairSharing`). The demo uses classical preemption to keep the story simple.

---

### Scenario 5 · Lenders get their quota back (reclaim)

**Tagline:** *Guarantees are real: borrowed capacity is reclaimed on demand.* · ~3 min

**Concepts showcased**
- `reclaimWithinCohort: Any`: a team claiming its own guaranteed quota evicts borrowers
- Eviction and **automatic re-queue** of the borrower's workload
- The difference between lending and giving away

**Steps**

| Step | Do | Expected result (`l40s-4x`) |
|---|---|---|
| 1 · Fill the pool | **▶ Run step** → Quotas & Queues | Research: 3 admitted (2 borrowed). Data Science: `bob-nb` admitted. **All 4 GPUs busy.** |
| 2 · Training claims its guaranteed quota | **▶ Run step**, then open **Live events** | `diana-prep` is **✓ Admitted** within seconds. One research job shows **↺ 1** and **⏳ Pending**. Event: `Preempted … reclaimed by lending queue` (live: Kueue's preemption event). Research meter drops to `2 / 1 (+1 borrowed)`. |

*(reference: research borrows 6 MIG slices, Data Science fills the pool, and Training's 4 jobs reclaim 4 slices.)*

**Under the hood**

```bash
oc get workloads -A | grep -E 'research|training'
oc get events -n research-team-project --field-selector reason=Preempted
```

**Talking points**
- "This is what makes sharing safe. Training **lent** its GPU while it was idle. The moment Training needed it, Kueue took it back."
- "Training didn't file a ticket or ask Research to stop. Its guarantee was honoured automatically, in seconds."
- "The evicted research job isn't lost. It goes back in the queue and resumes when capacity frees up. With checkpointing, it continues where it left off."
- "Teams can afford to share **because** the guarantee is enforced. That's how you get high utilisation without political fights over GPUs."

**Likely questions**
- *"Which borrower gets evicted?"* Kueue picks the lowest-priority, most recently admitted borrowed workloads first.
- *"Can I protect some borrowed work?"* Yes, through priorities, `borrowWithinCohort` policies and `lendingLimit` on the lender.

---

### Scenario 6 · Priority & preemption

**Tagline:** *Production never waits behind dev.* · ~3 min

**Concepts showcased**
- PriorityClasses as business priority (`gpuaas-production` 1000 > `gpuaas-dev` 100)
- `withinClusterQueue: LowerPriority`: preemption inside a team's own budget
- A strict budget (`borrowingLimit: 0`): production can't simply borrow its way out

**Steps**

| Step | Do | Expected result (`l40s-4x`) |
|---|---|---|
| 1 · Dev experiments fill the inference quota | **▶ Run step** → Quotas & Queues | `alice-dev` admitted. The inference meter is full at `1 / 1`, with borrowing limit 0. |
| 2 · A production deployment arrives | **▶ Run step** | `alice-prod` is **✓ Admitted** in seconds. `alice-dev` shows **↺ 1 ⏳ Pending** (re-queued, not deleted). Other teams' GPUs are untouched. |

*(reference: 2 dev jobs fill 2 L40S, and production evicts one of them.)*

**Under the hood**

```bash
oc get priorityclass | grep gpuaas
oc get workloads -n inference-team-project -o wide
```

**Talking points**
- "Priority is a **platform contract**, not a Slack negotiation. Production carries priority 1000 and experiments 100."
- "The inference budget is strict: one GPU, no borrowing. When production arrived, Kueue made room *inside Alice's own budget* by pausing her experiment. It didn't steal from other teams."
- "The experiment re-queues automatically and resumes when production finishes. Nobody restarts anything by hand."
- "We set the PriorityClasses to `preemptionPolicy: Never`, so Kueue, the quota-aware layer, makes every GPU eviction decision. The scheduler can't make a conflicting one."

---

### Scenario 7 · Gang scheduling for distributed training

**Tagline:** *4 GPUs or nothing: no partial starts, no deadlock.* · ~3 min

**Concepts showcased**
- All-or-nothing admission of multi-pod jobs (a Kueue workload with `parallelism = 4`)
- No wasted GPUs on half-started jobs blocked at a barrier
- One ResourceClaim per worker, each on a distinct device and node

**Steps**

| Step | Do | Expected result (`l40s-4x`) |
|---|---|---|
| 1 · One GPU is busy | **▶ Run step** → Quotas & Queues | `bob-finetune` admitted. 3 GPUs free. |
| 2 · Training submits a 4-GPU distributed job | **▶ Run step** | `diana-llm-train ×4` is **⏳ Pending** with **no claims** and no tiles lit, although 3 GPUs are free. Training's limit (1 guaranteed + 3 borrowable) would allow 4, but only 3 are free. |
| 3 · Capacity frees → all 4 start together | **▶ Run step**, then switch to **Overview** | Bob's job is deleted, and **all 4 tiles turn amber at the same moment**. DRA Explorer shows 4 claims on 4 different nodes. |

**Under the hood**

```bash
oc get workloads -n training-team-project
oc get pods -n training-team-project -o wide     # 4 pods, 4 nodes, same start time
```

**Talking points**
- "Distributed training needs *all* its workers. If 3 of 4 start, they block at the first all-reduce and burn three GPUs doing nothing, possibly for hours."
- "Kueue admits the job **as a whole**. Three free GPUs aren't enough, so it waits and holds nothing."
- "As soon as the fourth GPU frees up, all four workers start in the same scheduling cycle, each with its own claim on a different node."
- "Gang admission is built into the Red Hat build of Kueue 1.5. It covers Kubeflow Trainer jobs, Ray, JobSet and plain Jobs."

---

### Scenario 8 · Portability with prioritized lists (no Kueue)

**Tagline:** *"Prefer an H100, else any ≥ 40 GiB GPU": one spec, any cluster.* · ~3 min

**Concepts showcased**
- DRA **prioritized list** (`firstAvailable`): ordered alternatives inside a single request
- Capability-based portability across GPU generations
- **Why DRA alone isn't GPUaaS**: without Kueue there is no quota, ordering or borrowing

**Steps**

| Step | Do | Expected result (`l40s-4x`) |
|---|---|---|
| 1 · Four portable jobs in the DRA sandbox | **▶ Run step** → DRA Explorer | 4 claims, **all on DeviceClass `gpuaas-large-memory`**: there is no H100, so every claim fell back to the second choice and landed on an L40S. *(reference: 4 land on L40S as first choice, and 2 fall back to H100.)* |
| 2 · Why you still want Kueue | **▶ Run step** → Portal (DRA Sandbox) | 2 more jobs show **⏳ Pending**: *"Unschedulable … pod sits Pending in kube-scheduler"*. They have no queue position, no quota, and no notion of who should go first. |

**Under the hood**

```bash
oc get resourceclaimtemplate gpuaas-flex -n dra-sandbox -o yaml     # firstAvailable: [gpuaas-h100, gpuaas-large-memory]
oc get resourceclaim -n dra-sandbox -o json | jq -r '.items[].status.allocation.devices.results[0].request'
#   gpu/gpuaas-large-memory   ← the sub-request that was satisfied
```

**Talking points**
- "One workload spec, in priority order: give me an H100 if you have one, otherwise anything with 40 GiB and a modern architecture. The claim records which alternative was used."
- "That's real portability. The same YAML runs on this L40S cluster, on an H100 cluster, or on next year's hardware."
- "Notice this namespace isn't governed by Kueue. When demand exceeds supply, pods just sit Pending in the scheduler: no budget, no fairness, no borrowing, no priority policy."
- "So **DRA answers 'which device'** and **Kueue answers 'who, how much, in what order'**. GPU-as-a-Service needs both."

> Run Scenario 8 after a reset. Sandbox jobs bypass Kueue and occupy GPUs that Kueue's quota
> accounting doesn't see, which is the point of the contrast.

---

### Scenario 9 · OpenShift AI: the data-scientist view

**Tagline:** *The same governance surfaces in the RHOAI dashboard.* · ~3 min (talk track, no actions)

**Concepts showcased**
- RHOAI ↔ Red Hat build of Kueue integration (`DataScienceCluster.spec.components.kueue.managementState: Unmanaged`)
- The **GPUaaS Infrastructure** page (`OdhDashboardConfig.spec.dashboardConfig.gpuaas: true`)
- Kueue workload states in the dashboard (`disableKueue: false`, Developer Preview)
- **Hardware profiles** bound to each team's LocalQueue

**Steps**
1. In the presenter panel, open storyline 9 and read the SAY text.
2. Switch to the **OpenShift AI dashboard → Observe & monitor → Infrastructure**. Show cluster accelerator capacity and per-ClusterQueue consumption and borrowing. Run Scenario 4 first to have data on screen.
3. **Observe & monitor → Workload metrics.** Pick a team project and show queued, admitted and preempted workloads.
4. **Settings → Environment setup → Hardware profiles.** Show **GPUaaS · Workbench (queued)** and **GPUaaS · Large workbench (queued)**, both bound to LocalQueue `gpu-queue`.
5. Optional: create a workbench in `ds-team-project` with a GPUaaS profile, and show the Kueue status on the Workbenches tab.

**Talking points**
- "Data scientists never see a ClusterQueue. They pick a hardware profile in the dashboard, and everything they launch flows through their team's queue and budget, the same governance we just watched."
- "Platform owners get the GPUaaS Infrastructure page: capacity, consumption per team, and borrowing over time."
- "Workbenches can't be suspended, so they belong in non-preemptive queues. Batch training and fine-tuning use the preemptible, borrowable capacity."

**Be precise about the current state**
- Hardware profiles express extended resources such as `nvidia.com/gpu`. Giving workbenches **DRA** GPUs needs the DRA extended-resource bridge (`DRAExtendedResource`). That is Technology Preview with a non-upgradeable feature set, so it is not enabled here (see `platform/99-optional-techpreview`).
- Check how the Infrastructure page counts DRA-allocated GPUs on your build before you highlight specific numbers.

---

### Scenario 10 · Idle notebook holds a GPU

**Tagline:** *An allocated GPU is a held GPU, used or not. Idle culling gives it back.* · ~4 min

**The client question this answers:** *"Application 1 (a notebook) has a GPU but isn't using it.
Application 2 needs a GPU and none are free. Does application 2 get the idle one?"*
**Not automatically.** Nothing in Kubernetes, DRA or Kueue takes an allocated device away because
it looks idle. The GPU comes back only through policy: idle culling, a shorter-lived workload
shape, or a queue design that makes the notebook preemptible.

**Concepts showcased**
- A notebook is a different workload shape from a job. It is a long-running StatefulSet with a DRA ResourceClaim, and it never "finishes", so it holds its device until it is stopped.
- Kueue's **StatefulSet integration**: the notebook is admitted through the team's LocalQueue like any job (📓 badge in the tables).
- **Non-preemptive queues for workbenches** (`ds-cq`: `withinClusterQueue: Never`), as RHOAI recommends, because a workbench can't be suspended and resumed without losing the user's session.
- **Allocation is not utilisation.** The scheduler sees "allocated" and nothing more.
- **Idle culling** is the release valve. Stopping the workbench deletes the claim, and Kueue immediately admits the waiting job.

**Steps**

| Step | Do | Expected result (`l40s-4x`) |
|---|---|---|
| 1 · Bob opens a GPU notebook; the cluster fills up | **▶ Run step** → Quotas & Queues | `📓 bob-notebook` **✓ Admitted**, with reason *"Workbench running — GPU allocated but idle (0% utilisation)"* in the simulator and *"The workload is admitted"* live. `alice-prod`, `charlie-exp` and `diana-prep` are admitted. **All 4 GPUs are busy and every meter is at `1 / 1`, so nobody is borrowing.** |
| 2 · A production fine-tune arrives and waits | **▶ Run step** | `bob-train` (production priority) is **⏳ Pending**, with live reason *"insufficient unused quota for nvidia.com/gpu-l40s in flavor default-flavor…"*. The notebook is **not** evicted, and no other team is touched. |
| 3 · Idle culling stops the notebook → the job starts | **▶ Run step** → DRA Explorer, then open **Live events** | The panel shows *"Culled idle workbench ds-team-project/bob-notebook"*. The notebook's claim disappears, and within a few seconds `bob-train` is **✓ Admitted** with a new claim on the freed L40S. |

*(reference profile: the notebook takes Data Science's single L40S, while inference runs 2 and research 1 to use the other three L40S.)*

You can also start a notebook by hand: in the **Portal**, set **Workload type → Notebook / workbench**.
**View YAML** then shows a `StatefulSet` instead of a `Job`. Stop it with the ✕ button.

**Under the hood**

```bash
oc get statefulset,pods,resourceclaims -n ds-team-project
oc get workloads -n ds-team-project                     # one Workload owned by the StatefulSet
oc get clusterqueue ds-cq -o jsonpath='{.spec.preemption}'
# {"withinClusterQueue":"Never","reclaimWithinCohort":"Any",...}
```

The "cull" in step 3 deletes the StatefulSet, which does the same thing to the GPU as RHOAI stopping an
idle workbench: the pod ends, the ResourceClaim is deleted and the device returns to the pool.

**Talking points**
- "This is the most common GPU-waste pattern we see: someone opens a notebook on a GPU, runs a cell, and walks away. The GPU shows 0% utilisation but it is fully allocated."
- "Kubernetes won't take it away, and it shouldn't. Utilisation isn't a contract. A notebook at 0% may be about to run the next cell, and killing it loses the user's state."
- "So the answer is **policy, not magic**:
  1. **Idle culling** in OpenShift AI (Settings → Cluster settings → *Stop idle workbenches*) returns idle notebooks automatically after a timeout you choose.
  2. **Right-size the notebook**: give interactive work a smaller or shared GPU (a MIG slice in the reference profile) and keep full GPUs for jobs.
  3. **Separate queues**: workbenches in a non-preemptive queue with a small quota; batch work in preemptible, borrowable queues.
  4. **Automate on telemetry**: DCGM exporter metrics (`DCGM_FI_DEV_GPU_UTIL`) let you alert on, report or charge back idle allocations."
- "Jobs are the opposite shape. They run, free the GPU and their claim disappears, which is why Kueue can queue, borrow and preempt them safely."

**Likely questions**
- *"Why not just make the notebook preemptible?"* You can, with `withinClusterQueue: LowerPriority` on a queue that hosts notebooks. But a workbench can't be suspended; Kueue would stop it and the user loses the session. RHOAI guidance is non-preemptive queues for workbenches.
- *"Does idle culling look at GPU usage?"* No. RHOAI's culler judges notebook **kernel/activity** idleness, not GPU utilisation. Confirm the exact behaviour on your RHOAI 3.5 build. For GPU-aware reclamation, alert or automate on DCGM metrics.
- *"Could the waiting job borrow instead?"* Only if someone has unused quota. In this scenario every team is inside its guarantee, which is exactly when idle allocations hurt most.

---

## 7. Free-form demo: the self-service portal

After the scripted storylines, let the audience drive. This works well for hands-on workshops.

1. **Self-Service Portal** → pick a persona (e.g. **Training Team · diana**).
2. Click an offering card. Locked cards can't be selected, and each card shows how many matching devices are free right now.
3. Fill the form:

   | Field | Meaning |
   |---|---|
   | **Workers (gang size)** | Pods in the Job. All are admitted together. |
   | **Priority** | `gpuaas-production` / `gpuaas-standard` / `gpuaas-dev` |
   | **Duration (seconds)** | How long the GPU job runs (`nvidia-smi` then `sleep`) |
   | **Job name** | Optional; auto-generated if empty |

4. **View YAML** shows exactly what will be applied: a ResourceClaimTemplate plus a Job with the Kueue queue label, the priority class and the claim reference.
5. **Request GPU**, then watch the workload table, the Overview tiles and Live events.
6. Use **✕** on a row to delete a job.

Fun live challenges for the audience:

- *"Can you get a GPU for Research beyond its borrowing limit?"* No: it queues.
- *"Submit a production job for Inference while dev is running."* It preempts.
- *"Submit a 4-worker job while one GPU is busy."* It waits as a gang.

---

## 8. Closing the demo

Press **Reset demo**, return to **Overview** with all tiles free, and close with:

> *"What you saw is a GPU operating model, not a script. DRA lets teams ask for **capabilities**
> and gives you a precise audit trail. Kueue turns a shared pool into **guaranteed budgets**
> that lend and reclaim idle capacity automatically, honour business **priority**, and start
> distributed jobs **all-or-nothing**. OpenShift AI puts it in front of data scientists as
> simple hardware profiles. It's all Kubernetes-native objects in your GitOps pipeline, on
> OpenShift 4.22 and OpenShift AI 3.5."*

Suggested next steps for the client:
1. Map their teams and GPU fleet into a catalog profile (`app/config/profiles/<client>/catalog.yaml`).
2. Run a pilot on one GPU node pool, starting with Kueue quotas and DRA DeviceClasses.
3. Review the Technology Preview items (Kueue DRA quota, partitionable devices, the extended-resource bridge) against their timeline.

---

## 9. Objection handling

| Objection | Response |
|---|---|
| "Is this supported in production?" | The DRA API and the Red Hat build of Kueue are production building blocks. **Kueue's DRA quota integration (`deviceClassMappings`) is Technology Preview in 4.22**, and so is the GPU Operator DRA mode, which uses `v1alpha1` CRDs. Position it as evaluation now, with a path to GA. See [ARCHITECTURE.md](ARCHITECTURE.md). |
| "We already use `nvidia.com/gpu` everywhere." | DRA and the classic request style can be bridged with `DRAExtendedResource` (Tech Preview): workloads keep `nvidia.com/gpu: 1`, DRA allocates the device, and Kueue charges one quota. |
| "Can we slice GPUs?" | MIG slices are DRA devices today, with static geometry. The `reference` profile shows `1g.10gb` slices. Dynamic partitioning (partitionable devices) is Tech Preview in 4.22. |
| "What about time-slicing / sharing?" | DRA supports sharing a standalone ResourceClaim between pods. Oversubscription models such as time-slicing are configured in the driver and need validating on your build. |
| "Multi-cluster?" | MultiKueue with Advanced Cluster Management extends the same queues across clusters. It's out of scope for this demo. |
| "Who sets the quotas?" | The platform team, as code. The whole demo is generated from one catalog file and applied with `oc`, so it fits GitOps (Argo CD) directly. |
| "Does preemption lose work?" | Evicted workloads are re-queued automatically. Use checkpointing for long training. Kueue can also wait for pods to be ready and back off on requeue. |
| "How is chargeback done?" | Kueue exports per-ClusterQueue usage metrics (Prometheus), and every ResourceClaim records which device a team held, so both utilisation and showback are measurable. |

---

## 10. Glossary

| Term | Meaning |
|---|---|
| **DRA** | Dynamic Resource Allocation: the Kubernetes API (`resource.k8s.io/v1`) for requesting devices by attributes instead of opaque counters |
| **CEL** | Common Expression Language, used in DeviceClass selectors, e.g. `device.capacity['gpu.nvidia.com'].memory.compareTo(quantity('40Gi')) >= 0` |
| **firstAvailable** | A DRA prioritized list: ordered alternatives within one device request |
| **CDI** | Container Device Interface: how the DRA kubelet plugin injects the GPU into the container |
| **Nominal quota** | A team's guaranteed share in its ClusterQueue |
| **Borrowing limit** | The maximum a ClusterQueue may borrow from its cohort |
| **Reclaim** | Evicting borrowed workloads so a lender can use its own nominal quota |
| **Gang admission** | Admitting all pods of a workload at once, or none |
| **deviceClassMappings** | Kueue configuration that counts DRA devices of given classes against a named quota resource (Tech Preview) |
| **Hardware profile** | An OpenShift AI object that defines workbench and serving resources and binds them to a Kueue LocalQueue |
| **Profile (demo)** | A catalog plus storylines for a given cluster (`reference`, `l40s-4x`), selected with `PROFILE=` |
