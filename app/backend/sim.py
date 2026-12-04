"""In-memory simulation of a DRA + Kueue GPUaaS cluster.

Lets presenters rehearse (or demo offline) the exact same UI that runs against
a live OpenShift 4.22 / RHOAI 3.5 cluster. The model is intentionally faithful
to the real control-plane behaviour:

* DRA: devices are published per node (ResourceSlice), requests match a
  DeviceClass selector, a ResourceClaim is created from a template at schedule
  time, allocated to concrete devices, and deleted when the pod finishes.
* Kueue: each tenant ClusterQueue has a nominal quota per DRA-mapped resource,
  queues share a cohort, unused quota can be borrowed, borrowed capacity is
  reclaimed, and higher-priority workloads preempt lower ones in the same
  queue. Multi-pod workloads are admitted all-or-nothing (gang semantics).
"""
from __future__ import annotations

import itertools
import random
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

from catalog import Catalog

_ids = itertools.count(1)


def _now() -> float:
    return time.time()


@dataclass
class Device:
    name: str
    node: str
    driver: str
    kind: str  # gpu | mig
    attributes: dict[str, Any]
    capacity: dict[str, str]
    parent: str | None = None
    claim: str | None = None  # "<ns>/<claim>"


@dataclass
class Workload:
    ns: str
    name: str
    tenant: str
    queue: str
    offering: str
    priority: str
    priority_value: int
    pods: int
    duration: int
    created: float = field(default_factory=_now)
    status: str = "Pending"  # Pending | Admitted | Finished | Evicted
    reason: str = "Waiting for quota"
    admitted_at: float | None = None
    finished_at: float | None = None
    claims: list[str] = field(default_factory=list)
    borrowed: int = 0
    evictions: int = 0
    origin: str = "portal"
    flavor: str | None = None
    kind: str = "job"  # job | notebook


class SimCluster:
    mode = "simulation"

    def __init__(self, catalog: Catalog, speed: float = 1.0):
        self.catalog = catalog
        self.speed = speed
        self.lock = threading.RLock()
        self.events: list[dict[str, Any]] = []
        self.devices: list[Device] = []
        self.workloads: list[Workload] = []
        self.claims: dict[str, dict[str, Any]] = {}
        self._build_inventory()
        self._stop = threading.Event()
        threading.Thread(target=self._loop, daemon=True).start()

    # ------------------------------------------------------------------ setup
    def _build_inventory(self) -> None:
        for node in self.catalog.sim_nodes:
            idx = 0
            for gpu in node["gpus"]:
                for _ in range(gpu.get("count", 1)):
                    base = {
                        "productName": gpu["productName"],
                        "architecture": gpu["architecture"],
                        "brand": "Nvidia",
                        "cudaComputeCapability": gpu["cudaComputeCapability"],
                        "driverVersion": "595.91.7",
                        "cudaDriverVersion": "13.2.0",
                        "index": idx,
                        "uuid": f"GPU-{uuid.uuid4()}",
                    }
                    mig = gpu.get("mig")
                    if mig:
                        for m in range(mig["count"]):
                            self.devices.append(Device(
                                name=f"gpu-{idx}-mig-{mig['profile']}-{m}",
                                node=node["name"], driver="gpu.nvidia.com", kind="mig",
                                attributes={**base, "profile": mig["profile"],
                                            "parentUUID": base["uuid"],
                                            "uuid": f"MIG-{uuid.uuid4()}"},
                                capacity={"memory": mig["memory"]},
                                parent=f"gpu-{idx}"))
                    else:
                        self.devices.append(Device(
                            name=f"gpu-{idx}", node=node["name"], driver="gpu.nvidia.com",
                            kind="gpu", attributes=base, capacity={"memory": gpu["memory"]}))
                    idx += 1
        self._event("Normal", "ResourceSlicePublished",
                    f"DRA driver gpu.nvidia.com published {len(self.devices)} devices "
                    f"on {len(self.catalog.sim_nodes)} nodes")

    def _event(self, etype: str, reason: str, msg: str, obj: str = "") -> None:
        self.events.append({"ts": _now(), "type": etype, "reason": reason,
                            "message": msg, "object": obj})
        del self.events[:-300]

    # ------------------------------------------------------------- quota math
    def nominal(self, queue: str, resource: str) -> int:
        return self.catalog.queue(queue)["quota"].get(resource, {}).get("nominal", 0)

    def borrowing_limit(self, queue: str, resource: str) -> int | None:
        return self.catalog.queue(queue)["quota"].get(resource, {}).get("borrowingLimit")

    def usage(self, queue: str, resource: str) -> int:
        return sum(w.pods for w in self.workloads
                   if w.status == "Admitted" and w.queue == queue
                   and self.catalog.offering(w.offering)["quotaResource"] == resource)

    def cohort_free(self, cohort: str, resource: str) -> int:
        """Unused capacity of the whole cohort (sum of nominal minus sum of usage)."""
        qs = [q["name"] for q in self.catalog.queues if q["cohort"] == cohort]
        return sum(self.nominal(q, resource) for q in qs) - sum(self.usage(q, resource) for q in qs)

    def _fits_quota(self, w: Workload, resource: str) -> tuple[bool, int, str]:
        q = self.catalog.queue(w.queue)
        nominal = self.nominal(w.queue, resource)
        used = self.usage(w.queue, resource)
        limit = self.borrowing_limit(w.queue, resource)
        if resource not in q["quota"] or (nominal == 0 and limit == 0):
            return False, 0, f"ClusterQueue {w.queue} has no quota for {resource}"
        if limit is not None and used + w.pods > nominal + limit:
            return False, 0, (f"exceeds borrowingLimit ({limit}) for {resource} in ClusterQueue "
                              f"{w.queue} (nominal {nominal}, in use {used})")
        if w.pods > self.cohort_free(q["cohort"], resource):
            return False, 0, (f"insufficient unused quota for {resource} in cohort {q['cohort']} "
                              f"(ClusterQueue {w.queue}: nominal {nominal}, in use {used})")
        borrow = max(0, used + w.pods - nominal) - max(0, used - nominal)
        return True, borrow, ""

    # ------------------------------------------------------------- DRA match
    def _matches(self, dev: Device, device_class: str) -> bool:
        m = self.catalog.device_class(device_class).get("match", {})
        if dev.kind != m.get("kind", "gpu"):
            return False
        a = dev.attributes
        if "productNameContains" in m and not any(
                s.lower() in a["productName"].lower() for s in m["productNameContains"]):
            return False
        if "profile" in m and a.get("profile") != m["profile"]:
            return False
        if "minMemoryGi" in m and int(dev.capacity["memory"].rstrip("Gi")) < m["minMemoryGi"]:
            return False
        if "minComputeCapability" in m:
            want = tuple(int(x) for x in m["minComputeCapability"].split("."))
            have = tuple(int(x) for x in a["cudaComputeCapability"].split(".")[:len(want)])
            if have < want:
                return False
        return True

    @staticmethod
    def _classes(offering: dict[str, Any]) -> list[str]:
        return offering.get("firstAvailable") or [offering["deviceClass"]]

    def _free_matching(self, offering: dict[str, Any]) -> int:
        return len([d for d in self.devices if d.claim is None
                    and any(self._matches(d, c) for c in self._classes(offering))])

    def _find_devices(self, offering: dict[str, Any], count: int) -> list[Device] | None:
        """Each pod gets its own claim; for a prioritized list (firstAvailable)
        every claim independently picks the first sub-request that can be met."""
        chosen: list[Device] = []
        for _ in range(count):
            for dc in self._classes(offering):
                free = [d for d in self.devices if d.claim is None and d not in chosen
                        and self._matches(d, dc)]
                if free:
                    chosen.append(free[0])
                    break
            else:
                return None
        return chosen

    # ------------------------------------------------------------- scheduler
    def _admit(self, w: Workload, devices: list[Device], borrow: int) -> None:
        w.status, w.admitted_at = "Admitted", _now()
        w.reason = ("Admitted by ClusterQueue " + w.queue) if w.queue else "Scheduled by kube-scheduler (no Kueue)"
        if w.kind == "notebook":
            w.reason = "Workbench running — GPU allocated but idle (0% utilisation); holds it until stopped"
        w.borrowed = borrow
        w.claims = []
        for i, d in enumerate(devices):
            cname = f"{w.name}-{i}-gpu-{uuid.uuid4().hex[:5]}"
            key = f"{w.ns}/{cname}"
            d.claim = key
            w.claims.append(key)
            self.claims[key] = {
                "namespace": w.ns, "name": cname, "workload": w.name,
                "template": self.catalog.offering(w.offering)["claimTemplate"],
                "deviceClass": next(c for c in self._classes(self.catalog.offering(w.offering))
                                    if self._matches(d, c)),
                "device": d.name, "node": d.node, "driver": d.driver,
                "pool": d.node, "pod": f"{w.name}-{i}-{uuid.uuid4().hex[:5]}",
                "state": "allocated,reserved", "created": _now(),
            }
        self._event("Normal", "Admitted" if w.queue else "Scheduled",
                    f"Workload {w.ns}/{w.name} " + (f"admitted by ClusterQueue {w.queue}" if w.queue
                                                   else "scheduled directly (no Kueue)")
                    + (f" (borrowing {borrow} from cohort)" if borrow else ""), w.name)
        for d in devices:
            self._event("Normal", "ResourceClaimAllocated",
                        f"ResourceClaim {d.claim} allocated device {d.name} on {d.node}", w.name)

    def _release(self, w: Workload) -> None:
        for key in w.claims:
            info = self.claims.pop(key, None)
            for d in self.devices:
                if d.claim == key:
                    d.claim = None
            if info:
                self._event("Normal", "ResourceClaimDeleted",
                            f"ResourceClaim {key} deleted — device {info['device']} returned to pool",
                            w.name)
        w.claims = []

    def _preempt_for(self, w: Workload, resource: str) -> bool:
        """Kueue Classical preemption.

        * reclaimWithinCohort: Any — if the request fits in our own nominal quota,
          evict workloads other queues admitted by borrowing.
        * withinClusterQueue: LowerPriority — evict lower-priority workloads in
          our own queue.
        Victims are only evicted if doing so actually lets the workload in.
        """
        offering = self.catalog.offering(w.offering)
        q = self.catalog.queue(w.queue)
        res_of = lambda x: self.catalog.offering(x.offering).get("quotaResource")  # noqa: E731
        candidates: list[Workload] = []
        if q.get("preemption", {}).get("reclaimWithinCohort", "Never") != "Never" and \
                self.usage(w.queue, resource) + w.pods <= self.nominal(w.queue, resource):
            candidates += sorted(
                [x for x in self.workloads if x.status == "Admitted" and x.borrowed
                 and x.queue and x.queue != w.queue and res_of(x) == resource
                 and self.catalog.queue(x.queue)["cohort"] == q["cohort"]],
                key=lambda x: (x.priority_value, -(x.admitted_at or 0)))
        if q.get("preemption", {}).get("withinClusterQueue", "Never") == "LowerPriority":
            candidates += sorted(
                [x for x in self.workloads if x.status == "Admitted" and x.queue == w.queue
                 and x.priority_value < w.priority_value and res_of(x) == resource],
                key=lambda x: (x.priority_value, -(x.admitted_at or 0)))
        victims: list[Workload] = []
        for v in candidates:
            victims.append(v)
            for x in victims:
                x.status = "_victim"
            held = {d.name: d.claim for d in self.devices if d.claim in
                    {k for x in victims for k in x.claims}}
            for d in self.devices:
                if d.name in held:
                    d.claim = None
            ok = self._fits_quota(w, resource)[0] and self._find_devices(offering, w.pods) is not None
            for d in self.devices:
                if d.name in held:
                    d.claim = held[d.name]
            for x in victims:
                x.status = "Admitted"
            if ok:
                break
        else:
            return False
        for v in victims:
            self._release(v)
            v.status, v.reason, v.admitted_at, v.borrowed = "Pending", "Preempted — requeued", None, 0
            v.evictions += 1
            why = "reclaimed by lending queue" if v.queue != w.queue else "higher-priority workload"
            self._event("Warning", "Preempted",
                        f"Workload {v.ns}/{v.name} evicted ({why} {w.ns}/{w.name}, "
                        f"priority {w.priority}); requeued automatically", v.name)
        return True

    def _schedule(self) -> None:
        pending = sorted([w for w in self.workloads if w.status == "Pending"],
                         key=lambda w: (-w.priority_value, w.created))
        for w in pending:
            offering = self.catalog.offering(w.offering)
            resource = offering.get("quotaResource")
            if w.queue is None:  # not Kueue-managed: straight to the kube-scheduler
                ok, borrow, why = True, 0, ""
            else:
                ok, borrow, why = self._fits_quota(w, resource)
                if not ok and self._preempt_for(w, resource):
                    ok, borrow, why = self._fits_quota(w, resource)
            if not ok:
                if w.reason != why:
                    w.reason = why
                    self._event("Normal", "Pending", f"Workload {w.ns}/{w.name}: {why}", w.name)
                continue
            devices = self._find_devices(offering, w.pods)
            if devices is None:
                prefix = ("Unschedulable (no Kueue — pod sits Pending in kube-scheduler): only "
                          if w.queue is None else "quota available but only ")
                why = (prefix + f"{self._free_matching(offering)}"
                       f" free device(s) match DeviceClass {' | '.join(self._classes(offering))}; "
                       f"gang needs {w.pods}")
                if w.reason != why:
                    w.reason = why
                    self._event("Normal", "Pending", f"Workload {w.ns}/{w.name}: {why}", w.name)
                continue
            self._admit(w, devices, borrow)

    def _complete(self) -> None:
        now = _now()
        for w in self.workloads:
            if w.status == "Admitted" and w.duration > 0 and \
                    now - (w.admitted_at or now) >= w.duration / self.speed:
                self._release(w)
                w.status, w.reason, w.finished_at = "Finished", "Job completed", now
                self._event("Normal", "Finished", f"Workload {w.ns}/{w.name} finished", w.name)
        # garbage-collect old finished workloads
        self.workloads = [w for w in self.workloads
                          if not (w.status == "Finished" and now - (w.finished_at or now) > 120)]

    def _loop(self) -> None:
        while not self._stop.is_set():
            with self.lock:
                self._complete()
                self._schedule()
            time.sleep(1)

    # ----------------------------------------------------------------- API
    def submit(self, tenant: str, offering: str, priority: str, pods: int, duration: int,
               name: str | None = None, origin: str = "portal", kind: str = "job") -> dict[str, Any]:
        t = self.catalog.tenant(tenant)
        o = self.catalog.offering(offering)
        if offering not in t["offerings"]:
            raise PermissionError(f"tenant {tenant} is not entitled to offering {offering}")
        p = self.catalog.priority(priority)
        with self.lock:
            w = Workload(ns=t["namespace"], name=name or f"{o['short']}-{next(_ids):03d}",
                         tenant=tenant, queue=t["clusterQueue"], offering=offering,
                         priority=priority, priority_value=p["value"],
                         pods=1 if kind == "notebook" else pods,
                         duration=0 if kind == "notebook" else duration, origin=origin, kind=kind)
            self.workloads.append(w)
            self._event("Normal", "Created",
                        ("Workbench" if kind == "notebook" else "Job") + f" {w.ns}/{w.name} submitted to "
                        + (f"LocalQueue {t['localQueue']} " if t.get('localQueue') else "namespace (no Kueue) ")
                        + f"({pods}× {o['displayName']}, priority {priority})", w.name)
            self._schedule()
            return {"namespace": w.ns, "name": w.name}

    def delete(self, ns: str, name: str, reason: str = "") -> None:
        with self.lock:
            for w in self.workloads:
                if w.ns == ns and w.name == name:
                    self._release(w)
                    self.workloads.remove(w)
                    what = "Workbench" if w.kind == "notebook" else "Job"
                    self._event("Normal", "Culled" if reason == "cull" else "Deleted",
                                f"{what} {ns}/{name} " + ("stopped by idle culling — GPU released"
                                                         if reason == "cull" else "deleted"), name)
                    break
            self._schedule()

    def reset(self) -> None:
        with self.lock:
            for w in list(self.workloads):
                self._release(w)
            self.workloads.clear()
            self._event("Normal", "Reset", "Demo environment reset")

    # ------------------------------------------------------------- snapshot
    def snapshot(self) -> dict[str, Any]:
        with self.lock:
            now = _now()
            return {
                "mode": self.mode,
                "cluster": self.catalog.sim_cluster,
                "nodes": self._nodes(),
                "devices": [self._dev(d) for d in self.devices],
                "deviceClasses": self.catalog.device_classes,
                "claims": sorted(self.claims.values(), key=lambda c: c["created"]),
                "queues": [self._queue(q) for q in self.catalog.queues],
                "workloads": [self._wl(w, now) for w in
                              sorted(self.workloads, key=lambda w: w.created, reverse=True)],
                "events": list(reversed(self.events[-80:])),
                "ts": now,
            }

    def _nodes(self) -> list[dict[str, Any]]:
        out = []
        for n in self.catalog.sim_nodes:
            devs = [d for d in self.devices if d.node == n["name"]]
            out.append({"name": n["name"], "instanceType": n.get("instanceType", ""),
                        "devices": len(devs), "allocated": len([d for d in devs if d.claim])})
        return out

    @staticmethod
    def _dev(d: Device) -> dict[str, Any]:
        return {"name": d.name, "node": d.node, "driver": d.driver, "kind": d.kind,
                "parent": d.parent, "attributes": d.attributes, "capacity": d.capacity,
                "claim": d.claim}

    def _queue(self, q: dict[str, Any]) -> dict[str, Any]:
        res = []
        for r, spec in q["quota"].items():
            used = self.usage(q["name"], r)
            nominal = self.nominal(q["name"], r)
            res.append({"resource": r, "flavor": spec.get("flavor", "default-flavor"),
                        "nominal": nominal, "borrowingLimit": spec.get("borrowingLimit"),
                        "used": used, "borrowed": max(0, used - nominal)})
        wls = [w for w in self.workloads if w.queue == q["name"]]
        return {"name": q["name"], "cohort": q["cohort"], "tenant": q["tenant"],
                "resources": res,
                "pending": len([w for w in wls if w.status == "Pending"]),
                "admitted": len([w for w in wls if w.status == "Admitted"]),
                "preemption": q.get("preemption", {})}

    def _wl(self, w: Workload, now: float) -> dict[str, Any]:
        o = self.catalog.offering(w.offering)
        remaining = None
        if w.status == "Admitted" and w.duration > 0:
            remaining = max(0, int(w.duration / self.speed - (now - (w.admitted_at or now))))
        return {"namespace": w.ns, "name": w.name, "tenant": w.tenant, "queue": w.queue,
                "offering": w.offering, "offeringName": o["displayName"],
                "priority": w.priority, "pods": w.pods, "status": w.status,
                "reason": w.reason, "borrowed": w.borrowed, "evictions": w.evictions,
                "claims": w.claims, "age": int(now - w.created), "remaining": remaining,
                "origin": w.origin, "kind": w.kind}
