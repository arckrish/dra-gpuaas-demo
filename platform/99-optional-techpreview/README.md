# Optional Technology Preview extensions — read before applying

Everything here needs `featureSet: CustomNoUpgrade`. **That cannot be undone and
blocks minor-version upgrades of the cluster.** Use it on a throwaway demo
cluster only. None of the core demo depends on it.

| File | What it unlocks | Status in OCP 4.22 docs |
|---|---|---|
| `featuregate-extended-resource.yaml` + `deviceclass-extended-resource.sh` | Workloads (incl. RHOAI hardware profiles / workbenches) keep requesting `nvidia.com/gpu: 1`; the scheduler turns that into a DRA ResourceClaim automatically, and Kueue counts it. | Technology Preview (`DRAExtendedResource`) |
| `featuregate-partitionable.yaml` | Partitionable devices: full GPU and its MIG-style partitions advertised together with `sharedCounters`; Kueue can charge quota in GPU memory (`gpu.memory`) via `sources: [{type: Counter}]`. | Technology Preview (`DRAPartitionableDevices`) |

Apply only ONE feature-gate file (or merge both lists into one `FeatureGate`).
The Kueue operator detects the gates and enables the matching Kueue features.
