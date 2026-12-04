# Architecture & support status

## The stack

```
 ┌──────────────────────────── GPUaaS Control Center (this repo, app/) ───────────────────────────┐
 │  Portal: "Standard · L40S" ─► Job + ResourceClaimTemplate ref + kueue.x-k8s.io/queue-name label │
 │  Views: DRA inventory · quotas/borrowing · claims · events · guided storylines                  │
 └───────────────┬──────────────────────────────────────────────────────────────┬─────────────────┘
                 │ create Job (tenant ns)                                         │ read
                 ▼                                                                ▼
 ┌─ Red Hat build of Kueue (openshift-kueue-operator) ─┐        ┌─ OpenShift AI 3.5 ───────────────────┐
 │ LocalQueue gpu-queue ─► ClusterQueue <team>-cq       │        │ DSC kueue: Unmanaged                 │
 │ cohort gpuaas-dra-cohort · nominal/borrowing quotas      │        │ Dashboard: GPUaaS Infrastructure page│
 │ deviceClassMappings: DeviceClass ─► quota resource   │        │ Kueue states · Workload metrics      │
 │ preemption: LowerPriority / reclaimWithinCohort      │        │ Hardware profiles ─► LocalQueue      │
 └───────────────┬──────────────────────────────────────┘        └──────────────────────────────────────┘
                 │ admits (unsuspends) Job
                 ▼
 ┌─ kube-scheduler + DRA (resource.k8s.io/v1) ─────────────────────────────────────────────────────┐
 │ ResourceClaimTemplate ─► ResourceClaim per pod ─► allocate device matching DeviceClass CEL       │
 │ DeviceClasses: gpuaas-h100 · gpuaas-l40s · gpuaas-mig-1g10gb · gpuaas-large-memory (+ driver's)  │
 └───────────────┬──────────────────────────────────────────────────────────────────────────────────┘
                 │ ResourceSlices (per node)            ▲ CDI device injection
                 ▼                                      │
 ┌─ NVIDIA GPU Operator v26.7, DRA mode (nvidia-gpu-operator) ─────────────────────────────────────┐
 │ GPUCluster: dra-driver-nvidia-gpu (gpu.nvidia.com), DCGM exporter · NVIDIADriver: kernel driver │
 └──────────────────────────────────────────────────────────────────────────────────────────────────┘
```

### How a request flows

1. A user picks a tier in the portal, e.g. **Standard · L40S**. The app creates a `batch/v1` Job in the team's namespace:
   - labelled `kueue.x-k8s.io/queue-name: gpu-queue`
   - with `priorityClassName` set
   - with a pod `resourceClaims` entry pointing at ResourceClaimTemplate `gpuaas-l40s`

   **Nowhere does it say `nvidia.com/gpu`.** Use **View YAML** in the portal to show it.
2. **Kueue** creates a Workload. Through `deviceClassMappings`, each requested `gpuaas-l40s` device counts as 1 `nvidia.com/gpu-l40s`. Kueue then checks:
   - the team ClusterQueue's nominal quota
   - its borrowing limit
   - spare capacity across the cohort

   It then admits the workload, queues it, or preempts lower-priority or borrowed work.
3. Once admitted, the **kube-scheduler** creates one ResourceClaim per pod from the template. It finds a device whose attributes satisfy the DeviceClass CEL, allocates it, and binds the pod to that node.
4. The **NVIDIA DRA kubelet plugin** injects the device through CDI.
5. When the pod ends, the claim is **deleted** and the device returns to the pool.

### Quota model in the demo (profile `reference`; see `app/config/profiles/l40s-4x` for the 4× L40S cluster)

| ClusterQueue | H100 (full) | L40S | MIG 1g.10gb | Notes |
|---|---|---|---|---|
| inference-cq | – | 2 (borrow 0) | 2 | Strict prod budget; preemption by priority |
| ds-cq | 2 | 1 | 4 | |
| research-cq | – | 1 | 4 (borrow ≤ 6) | Heavy borrower |
| training-cq | 2 (borrow ≤ 2) | – | 4 | Gang jobs up to 4× H100 |
| **physical** | **4** | **4** | **14** (2× H100 `all-1g.10gb`) | Σ nominal = physical |

`dra-sandbox` is deliberately **not** Kueue-managed. Storyline 8 uses it to contrast plain DRA with DRA plus Kueue.

## Support status (from the OCP 4.22 / RHOAI 3.5 / GPU Operator 26.7 docs in this repo)

| Capability | Used for | Status |
|---|---|---|
| DRA core API `resource.k8s.io/v1` (DeviceClass, ResourceSlice, ResourceClaim, ResourceClaimTemplate) | Everything | Documented without a TP banner in OCP 4.22 Nodes §2.15 |
| Prioritized list (`firstAvailable`) | Flex tier, storyline 8 | Documented in OCP 4.22 Nodes §2.15 |
| NVIDIA GPU Operator **DRA mode** (GPUCluster / NVIDIADriver, `nvidia.com/v1alpha1`, DRA driver v0.5.x) | DRA driver | New in GPU Operator 26.7; requires OCP 4.21+, validated on 4.22; driver ≥ 580. Pre-1.0 driver and v1alpha1 CRs, so check NVIDIA's support matrix |
| Red Hat build of Kueue Operator (1.5) | Quotas, cohorts, preemption, gang admission | GA |
| **Kueue DRA integration** (`deviceClassMappings`) | DRA devices counted against quota | **Technology Preview** (OCP 4.21+) |
| RHOAI Kueue integration `managementState: Unmanaged` | RHOAI ↔ RH build of Kueue | Supported (`Managed`/embedded is deprecated) |
| RHOAI dashboard `gpuaas` flag (GPUaaS Infrastructure page) | Storyline 9 | Listed without preview label (default `true`) |
| RHOAI dashboard `disableKueue: false` | Kueue states in dashboard | Developer Preview |
| Hardware profiles | Workbench → LocalQueue binding | GA |
| DRA extended-resource bridge (`DRAExtendedResource`) | Optional: `nvidia.com/gpu` requests satisfied by DRA (RHOAI workbenches) | Technology Preview, `CustomNoUpgrade` (irreversible) |
| Partitionable devices (`DRAPartitionableDevices`) + Kueue counter quota | Optional: dynamic MIG, GPU-memory quotas | Technology Preview, `CustomNoUpgrade` (irreversible) |
| Kueue consumable-capacity quota | Not used | OCP 5.0+ only |

**Messaging tip for clients:** DRA scheduling and Kueue governance are production-grade building
blocks. The *glue* that charges DRA devices to Kueue quota is Technology Preview in 4.22. Position
the demo as "the GPUaaS operating model, available now for evaluation, on a GA-bound path".

## Known gaps & verification points

- **NVIDIA attribute names.** The DeviceClass CEL uses these attributes of the `gpu.nvidia.com` driver:
  - `type` (`gpu` / `mig`)
  - `productName`
  - `profile`
  - `cudaComputeCapability`
  - `capacity.memory`

  `./platform/install.sh verify` prints the attributes your nodes actually publish. Adjust the profile's `catalog.yaml` if any differ.
- **MIG under DRA.** The GPU Operator 26.7 guide lists the `mig.nvidia.com` DeviceClass but does not document MIG reconfiguration in DRA mode. See `platform/01-gpu-operator-dra/mig-node-label.md`. If MIG is not available, remove the Economy tier from the catalog.
- **HardwareProfile YAML.** The RHOAI 3.5 docs show the UI only. `05-rhoai/hardwareprofiles.yaml` is the equivalent CR (`infrastructure.opendatahub.io/v1`). Confirm it with `oc explain`.
- **DRA and hardware profiles.** Profiles express extended resources, so a workbench GPU through DRA needs the TP extended-resource bridge. Without it, profiles still route workbenches through Kueue for CPU and memory.
- **The RHOAI GPUaaS dashboard and DRA.** Verify which accelerator counters the dashboard's Infrastructure page shows for DRA-allocated GPUs on your build. The Control Center is the DRA-native view of devices and claims.
- **Kueue resource names.** The demo uses `nvidia.com/gpu-h100`, `nvidia.com/gpu-l40s` and `nvidia.com/mig-1g.10gb` as logical quota names. They are not node resources.
