# MIG partitioning under DRA

The demo catalog expects one GPU node whose H100s are partitioned `all-1g.10gb`
(7 slices per GPU). MIG geometry is configured statically on the node; the DRA
driver then publishes every MIG slice as its own device in the ResourceSlice
(`profile` attribute, e.g. `1g.10gb`).

```bash
NODE=<gpu-node>
oc label node/$NODE nvidia.com/mig.config=all-1g.10gb --overwrite
# drain GPU workloads first; check the MIG manager logs if present:
oc -n nvidia-gpu-operator logs ds/nvidia-mig-manager --all-containers -f --prefix
oc get resourceslice -o yaml | grep -E 'name: gpu-.*mig|profile'
```

The GPU Operator 26.7 guide does not document MIG management in DRA mode in
detail (it lists the `mig.nvidia.com` DeviceClass only). Validate on your build;
if MIG reconfiguration is not available in DRA mode, partition the GPUs
(`nvidia-smi mig ...` / mig-parted) before switching the node to DRA, or drop the
Economy tier from `app/config/catalog.yaml`.

Dynamic MIG via *partitionable devices* (`sharedCounters`/`consumesCounters`) is
**Technology Preview** in OCP 4.22 and requires a `CustomNoUpgrade` feature set —
see `platform/99-optional-techpreview/`.
