"""Exercises live.LiveCluster._build() against fake Kubernetes API responses
shaped like OCP 4.22 / Kueue v1beta2 objects (no cluster required)."""
import sys
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))

import live  # noqa: E402
from catalog import Catalog  # noqa: E402

NOW = datetime.now(timezone.utc).isoformat()

SLICE = {"spec": {"driver": "gpu.nvidia.com", "nodeName": "worker-gpu-1", "pool": {"name": "worker-gpu-1"},
                  "devices": [
                      {"name": "gpu-0", "attributes": {"type": {"string": "gpu"}, "productName": {"string": "NVIDIA L40S"},
                                                       "architecture": {"string": "Ada Lovelace"},
                                                       "cudaComputeCapability": {"version": "8.9.0"}},
                       "capacity": {"memory": {"value": "48Gi"}}},
                      {"name": "gpu-1-mig-1g10gb-0", "attributes": {"type": {"string": "mig"}, "profile": {"string": "1g.10gb"},
                                                                    "productName": {"string": "NVIDIA H100 80GB HBM3"}},
                       "capacity": {"memory": {"value": "10Gi"}}}]}}
CD_SLICE = {"spec": {"driver": "compute-domain.nvidia.com", "nodeName": "worker-gpu-1", "pool": {"name": "x"},
                     "devices": [{"name": "channel-0", "attributes": {}}]}}
CLAIM = {"metadata": {"namespace": "inference-team-project", "name": "l40s-abc-0-gpu-xyz", "creationTimestamp": NOW},
         "spec": {"devices": {"requests": [{"name": "gpu", "exactly": {"deviceClassName": "gpuaas-l40s"}}]}},
         "status": {"allocation": {"devices": {"results": [{"driver": "gpu.nvidia.com", "pool": "worker-gpu-1", "device": "gpu-0", "request": "gpu"}]}},
                    "reservedFor": [{"resource": "pods", "name": "l40s-abc-0-q7x"}]}}
CQ = {"metadata": {"name": "inference-cq"}, "spec": {"cohortName": "gpuaas-dra-cohort", "resourceGroups": [
    {"flavors": [{"name": "default-flavor", "resources": [{"name": "nvidia.com/gpu-l40s", "nominalQuota": 2, "borrowingLimit": 0}]}]}]},
      "status": {"pendingWorkloads": 0, "admittedWorkloads": 1,
                 "flavorsUsage": [{"name": "default-flavor", "resources": [{"name": "nvidia.com/gpu-l40s", "total": "1", "borrowed": "0"}]}]}}
WL = {"metadata": {"namespace": "inference-team-project", "name": "job-l40s-abc-1234", "creationTimestamp": NOW,
                   "ownerReferences": [{"kind": "Job", "name": "l40s-abc"}]},
      "spec": {"queueName": "gpu-queue", "podSets": [{"name": "main", "count": 1}]},
      "status": {"admission": {"clusterQueue": "inference-cq"},
                 "conditions": [{"type": "QuotaReserved", "status": "True"}, {"type": "Admitted", "status": "True", "message": "ok"}]}}


def fake_list_cluster(group, version, plural):
    return {"items": {"resourceslices": [SLICE, CD_SLICE], "deviceclasses": [
        {"metadata": {"name": "gpuaas-l40s"}, "spec": {"selectors": [{"cel": {"expression": "device.driver == 'gpu.nvidia.com'"}}]}}],
        "clusterqueues": [CQ]}.get(plural, [])}


def fake_list_ns(group, version, ns, plural):
    if ns != "inference-team-project":
        return {"items": []}
    return {"items": {"resourceclaims": [CLAIM], "workloads": [WL]}.get(plural, [])}


def test_build_snapshot():
    with mock.patch.object(live.LiveCluster, "__init__", lambda self, cat: None):
        lc = live.LiveCluster(None)
    lc.catalog = Catalog()
    lc._cluster_info = lc.catalog.cluster
    lc.co = mock.Mock(list_cluster_custom_object=fake_list_cluster, list_namespaced_custom_object=fake_list_ns)
    pod = NS(metadata=NS(name="l40s-abc-0-q7x", labels={"batch.kubernetes.io/job-name": "l40s-abc"}))
    job = NS(metadata=NS(namespace="inference-team-project", name="l40s-abc", creation_timestamp=NOW,
                         labels={"gpuaas.demo/managed": "true", "gpuaas.demo/offering": "l40s", "gpuaas.demo/origin": "portal"}),
             spec=NS(template=NS(spec=NS(priority_class_name="gpuaas-production")), parallelism=1, completions=1),
             status=NS(succeeded=0))
    lc.core = mock.Mock()
    lc.core.list_namespaced_pod.side_effect = lambda ns: NS(items=[pod] if ns == "inference-team-project" else [])
    lc.core.list_namespaced_event.return_value = NS(items=[])
    lc.batch = mock.Mock()
    lc.batch.list_namespaced_job.side_effect = lambda ns: NS(items=[job] if ns == "inference-team-project" else [])
    lc.apps = mock.Mock()
    lc.apps.list_namespaced_stateful_set.return_value = NS(items=[])

    s = lc._build()
    assert len(s["devices"]) == 2  # compute-domain channel filtered out
    gpu0 = next(d for d in s["devices"] if d["name"] == "gpu-0")
    assert gpu0["claim"] == "inference-team-project/l40s-abc-0-gpu-xyz"
    assert gpu0["attributes"]["productName"] == "NVIDIA L40S"
    assert s["claims"][0]["workload"] == "l40s-abc" and s["claims"][0]["state"] == "allocated,reserved"
    w = s["workloads"][0]
    assert (w["name"], w["status"], w["priority"], w["offering"]) == ("l40s-abc", "Admitted", "gpuaas-production", "l40s")
    q = next(q for q in s["queues"] if q["name"] == "inference-cq")
    l40s = next(r for r in q["resources"] if r["resource"] == "nvidia.com/gpu-l40s")
    assert (l40s["nominal"], l40s["used"], l40s["borrowingLimit"]) == (2, 1, 0)
    assert next(q for q in s["queues"] if q["name"] == "ds-cq")["missing"] is True
