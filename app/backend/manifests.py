"""Builds Kubernetes manifests from the catalog.

Shared by the live backend (to create objects), the UI's "View YAML" panel and
platform/generate.py (to render the platform layer), so what the presenter shows
is exactly what gets applied.
"""
from __future__ import annotations

import re
from typing import Any

from catalog import Catalog

DRA_API = "resource.k8s.io/v1"
KUEUE_API = "kueue.x-k8s.io/v1beta2"
DEMO_LABEL = "gpuaas.demo/managed"


def _cel_selector(cel: str) -> list[dict[str, Any]]:
    return [{"cel": {"expression": " ".join(cel.split())}}]


def device_class(dc: dict[str, Any]) -> dict[str, Any]:
    return {
        "apiVersion": DRA_API,
        "kind": "DeviceClass",
        "metadata": {
            "name": dc["name"],
            "labels": {DEMO_LABEL: "true", "gpuaas.demo/tier": dc["tier"].lower()},
            "annotations": {"gpuaas.demo/description": dc["description"]},
        },
        "spec": {"selectors": _cel_selector(dc["cel"])},
    }


def claim_template(cat: Catalog, offering: dict[str, Any], namespace: str) -> dict[str, Any]:
    """ResourceClaimTemplate for one offering. Note the double spec.spec."""
    if offering.get("firstAvailable"):
        request = {
            "name": "gpu",
            "firstAvailable": [
                {"name": re.sub(r"[^a-z0-9-]", "-", dc.lower()), "deviceClassName": dc}
                for dc in offering["firstAvailable"]
            ],
        }
    else:
        request = {"name": "gpu", "exactly": {"deviceClassName": offering["deviceClass"]}}
    return {
        "apiVersion": DRA_API,
        "kind": "ResourceClaimTemplate",
        "metadata": {
            "name": offering["claimTemplate"],
            "namespace": namespace,
            "labels": {DEMO_LABEL: "true", "gpuaas.demo/offering": offering["id"]},
        },
        "spec": {"spec": {"devices": {"requests": [request]}}},
    }


def _pod_spec(cat: Catalog, offering: dict[str, Any], priority: str, script: str,
              restart: str) -> dict[str, Any]:
    return {
        "restartPolicy": restart,
        "priorityClassName": priority,
        "terminationGracePeriodSeconds": 5,
        "resourceClaims": [{"name": "gpu", "resourceClaimTemplateName": offering["claimTemplate"]}],
        "containers": [{
            "name": "workload",
            "image": cat.settings.get("workloadImage", "nvcr.io/nvidia/cuda:12.9.1-base-ubi9"),
            "command": ["/bin/bash", "-c", script],
            "resources": {
                "claims": [{"name": "gpu"}],
                "requests": {"cpu": "100m", "memory": "128Mi"},
                "limits": {"memory": "256Mi"},
            },
            "securityContext": {
                "allowPrivilegeEscalation": False,
                "capabilities": {"drop": ["ALL"]},
                "runAsNonRoot": True,
                "seccompProfile": {"type": "RuntimeDefault"},
            },
        }],
    }


def _labels(tenant: dict[str, Any], offering: dict[str, Any], name: str, kind: str) -> dict[str, str]:
    return {DEMO_LABEL: "true", "gpuaas.demo/offering": offering["id"],
            "gpuaas.demo/tenant": tenant["id"], "gpuaas.demo/workload": name,
            "gpuaas.demo/kind": kind}


def gpu_job(cat: Catalog, tenant: dict[str, Any], offering: dict[str, Any], name: str,
            priority: str, pods: int, duration: int) -> dict[str, Any]:
    """A Kueue-managed batch Job whose pods each get one DRA device.

    `parallelism == completions == pods`, so Kueue treats the Job as a single
    workload and admits all pods together (gang semantics).
    """
    pod_labels = _labels(tenant, offering, name, "job")
    labels = dict(pod_labels)
    if tenant.get("localQueue"):
        labels["kueue.x-k8s.io/queue-name"] = tenant["localQueue"]
    script = (
        'echo "GPUaaS job ${HOSTNAME:-pod} | offering=' + offering["displayName"] + '"; '
        "nvidia-smi -L || true; "
        "nvidia-smi --query-gpu=name,memory.total,uuid --format=csv,noheader || true; "
        f"sleep {int(duration)}"
    )
    return {
        "apiVersion": "batch/v1",
        "kind": "Job",
        "metadata": {"name": name, "namespace": tenant["namespace"], "labels": labels},
        "spec": {
            "parallelism": pods,
            "completions": pods,
            "completionMode": "Indexed",
            "backoffLimit": 0,
            "ttlSecondsAfterFinished": 300,
            "template": {"metadata": {"labels": pod_labels},
                         "spec": _pod_spec(cat, offering, priority, script, "Never")},
        },
    }


def notebook(cat: Catalog, tenant: dict[str, Any], offering: dict[str, Any], name: str,
             priority: str) -> dict[str, Any]:
    """A long-running, single-replica StatefulSet holding one DRA GPU — the same
    workload shape as an OpenShift AI workbench. Admitted through Kueue's
    StatefulSet integration; it keeps its GPU until it is stopped (culled)."""
    pod_labels = _labels(tenant, offering, name, "notebook") | {"app": name}
    labels = _labels(tenant, offering, name, "notebook")
    if tenant.get("localQueue"):
        labels["kueue.x-k8s.io/queue-name"] = tenant["localQueue"]
    script = ('echo "Workbench ${HOSTNAME:-pod} started | offering=' + offering["displayName"] + '"; '
              "nvidia-smi -L || true; trap 'exit 0' TERM; sleep infinity & wait")
    return {
        "apiVersion": "apps/v1",
        "kind": "StatefulSet",
        "metadata": {"name": name, "namespace": tenant["namespace"], "labels": labels},
        "spec": {
            "replicas": 1,
            "serviceName": name,
            "selector": {"matchLabels": {"app": name}},
            "template": {"metadata": {"labels": pod_labels},
                         "spec": _pod_spec(cat, offering, priority, script, "Always")},
        },
    }
