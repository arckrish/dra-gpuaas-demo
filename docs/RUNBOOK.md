# Presenter runbook: 30-minute client demo

## Before the meeting (T-30 min)

- [ ] **Live:** run `./platform/install.sh verify`. Check that every GPUaaS DeviceClass matches devices, all 4 ClusterQueues are `Active`, and the LocalQueues exist.
- [ ] **Live:** open the Control Center Route and confirm the badge shows **● LIVE** with the right OCP and RHOAI versions.
- [ ] **Live:** pre-pull the workload image on GPU nodes so admission → Running is instant. For example, submit one Economy job and let it finish.
- [ ] **Rehearse:** `make run-sim` gives the same storylines on your laptop. Use it as a fallback if the cluster misbehaves.
- [ ] Open the browser tabs:
  1. Control Center
  2. RHOAI dashboard → *Observe & monitor → Infrastructure*
  3. A terminal with `oc` logged in, for the technical audience
- [ ] Press **Reset demo** (top right).

## Flow

| Time | Storyline (Presenter ▸) | View | What to point at |
|---|---|---|---|
| 0–3 | Intro | Overview | Badges show OCP 4.22.22 / RHOAI 3.5. "One GPU estate, many teams, governed as a service." |
| 3–6 | **1 · The GPU estate** | Overview → DRA | Hover a tile to see its attributes. MIG slices are first-class devices. Then show the DeviceClass CEL. |
| 6–9 | **2 · Request by capability** | Portal → DRA | Click **View YAML**: there is no `nvidia.com/gpu`. Run the step and watch the tile turn blue and the claim appear. It is deleted after 45 s. |
| 9–11 | **3 · Self-service tiers** | Portal | Locked cards. The H100 request is refused. |
| 11–15 | **4 · Quota + borrowing** | Queues | Hatched borrowed segment. The over-limit job waits (simulator: "exceeds borrowingLimit"; live Kueue: "insufficient unused quota … in flavor default-flavor"). It waits, it does not fail. |
| 15–18 | **5 · Reclaim** | Queues + Live events | `Preempted … reclaimed by lending queue`. Research jobs re-queue on their own. |
| 18–21 | **6 · Priority** | Queues | The production job admitted in seconds; the dev job shows `↺ 1` and is pending. |
| 21–24 | **7 · Gang** | Queues → Overview | The gang shows "free device(s)… gang needs 4". After the delete step, all 4 H100 tiles light up at once. |
| 24–27 | **8 · Prioritized list** | DRA | 4 claims on `gpuaas-l40s` and 2 on `gpuaas-large-memory` (H100). Then the extras sit Pending with no queue. |
| 27–30 | **9 · OpenShift AI** | RHOAI dashboard | GPUaaS Infrastructure page and Workload metrics. Hardware profiles point to `gpu-queue`. |
| 30–34 | **10 · Idle notebook** | Queues → DRA | 📓 notebook holds a GPU at 0%. The production job waits because ds-cq is non-preemptive and nothing is borrowed. Cull → claim deleted → job admitted. |

Every step carries its own **SAY** text and **CLI equivalent** in the panel. For technical
audiences, paste the CLI into the terminal next to the UI.

## Handling questions

- **"Is this supported?"** The DRA API and Kueue are production building blocks. Kueue's DRA quota integration is Technology Preview in 4.22. See [ARCHITECTURE.md](ARCHITECTURE.md#support-status-from-the-ocp-422--rhoai-35--gpu-operator-267-docs-in-this-repo).
- **"Can RHOAI workbenches get DRA GPUs?"** Hardware profiles request extended resources, so this needs the DRA extended-resource bridge (TP). The scheduler then turns the request into a ResourceClaim, and Kueue charges the same quota (`platform/99-optional-techpreview`).
- **"Can we slice GPUs dynamically?"** Partitionable devices are TP in 4.22. Today the demo uses static MIG geometry, and each slice is a DRA device.
- **"Multi-cluster?"** Out of scope for this demo. MultiKueue with ACM is the path to a cross-cluster GPU pool.

## Recovery

| Symptom | Fix |
|---|---|
| Workloads stay `Pending` with "no quota" | `oc get kueues.kueue.openshift.io cluster -o yaml`: check that `deviceClassMappings` is present, then `oc get clusterqueue -o wide` |
| Admitted but pods stay `Pending` | `oc describe pod`: a DeviceClass CEL may not match. Check the attributes with `./platform/install.sh verify` |
| A job name already exists | Press **Reset demo**. In live mode, Job deletion takes a few seconds |
| Pods stuck `Terminating` | `oc delete pod -n <ns> -l gpuaas.demo/managed=true --force --grace-period=0` |
| Cluster unreachable mid-demo | Switch to `make run-sim` on your laptop. It has the same storylines and UI |
