"""Live adapter: reads/writes a real OpenShift 4.22 + Red Hat build of Kueue cluster.

Produces exactly the same snapshot shape as sim.SimCluster so the UI is
mode-agnostic.
"""
from __future__ import annotations

import logging
import secrets
import threading
import time
from datetime import datetime, timezone
from typing import Any

from kubernetes import client, config
from kubernetes.client.rest import ApiException

import manifests
from catalog import Catalog

log = logging.getLogger("gpuaas.live")

DRA = ("resource.k8s.io", "v1")
KUEUE = ("kueue.x-k8s.io", "v1beta2")


def _ts(value: Any) -> float:
    if not value:
        return 0.0
    if isinstance(value, datetime):
        return value.timestamp()
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def _attr(v: dict[str, Any]) -> Any:
    for k in ("string", "int", "bool", "version"):
        if k in v:
            return v[k]
    return v


def _cond(obj: dict[str, Any], ctype: str) -> dict[str, Any] | None:
    return next((c for c in obj.get("status", {}).get("conditions", []) or []
                 if c.get("type") == ctype), None)


def _qty_int(v: Any) -> int:
    try:
        return int(str(v))
    except (TypeError, ValueError):
        try:
            return int(float(str(v)))
        except ValueError:
            return 0


class LiveCluster:
    mode = "live"

    def __init__(self, catalog: Catalog):
        self.catalog = catalog
        try:
            config.load_incluster_config()
        except config.ConfigException:
            config.load_kube_config()
        self.core = client.CoreV1Api()
        self.batch = client.BatchV1Api()
        self.apps = client.AppsV1Api()
        self.co = client.CustomObjectsApi()
        self._cache: tuple[float, dict[str, Any]] | None = None
        self._lock = threading.Lock()
        self._cluster_info = self._detect_cluster()

    # --------------------------------------------------------------- helpers
    def _list_cluster(self, group_version: tuple[str, str], plural: str) -> list[dict[str, Any]]:
        try:
            return self.co.list_cluster_custom_object(*group_version, plural).get("items", [])
        except ApiException as e:
            if e.status not in (403, 404):
                log.warning("list %s failed: %s", plural, e.reason)
            return []

    def _list_ns(self, group_version: tuple[str, str], plural: str) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for ns in self.catalog.namespaces():
            try:
                out += self.co.list_namespaced_custom_object(*group_version, ns, plural).get("items", [])
            except ApiException as e:
                if e.status not in (403, 404):
                    log.warning("list %s/%s failed: %s", ns, plural, e.reason)
        return out

    def _detect_cluster(self) -> dict[str, Any]:
        info = dict(self.catalog.cluster)
        try:
            cv = self.co.get_cluster_custom_object("config.openshift.io", "v1", "clusterversions", "version")
            info["ocpVersion"] = cv.get("status", {}).get("desired", {}).get("version", info["ocpVersion"])
        except ApiException:
            pass
        try:
            dscs = self.co.list_cluster_custom_object(
                "datasciencecluster.opendatahub.io", "v2", "datascienceclusters").get("items", [])
            if dscs:
                rel = dscs[0].get("status", {}).get("release", {})
                info["rhoaiVersion"] = rel.get("version", info["rhoaiVersion"])
        except ApiException:
            pass
        try:
            infra = self.co.get_cluster_custom_object("config.openshift.io", "v1", "infrastructures", "cluster")
            info["name"] = infra.get("status", {}).get("infrastructureName", info["name"])
        except ApiException:
            pass
        return info

    # ----------------------------------------------------------------- API
    def submit(self, tenant: str, offering: str, priority: str, pods: int, duration: int,
               name: str | None = None, origin: str = "portal", kind: str = "job") -> dict[str, Any]:
        t = self.catalog.tenant(tenant)
        o = self.catalog.offering(offering)
        if offering not in t["offerings"]:
            raise PermissionError(f"tenant {tenant} is not entitled to offering {offering}")
        self.catalog.priority(priority)
        ns = t["namespace"]
        rct = manifests.claim_template(self.catalog, o, ns)
        try:
            self.co.create_namespaced_custom_object(*DRA, ns, "resourceclaimtemplates", rct)
        except ApiException as e:
            if e.status != 409:
                raise
        wname = name or f"{'nb' if kind == 'notebook' else o['short']}-{secrets.token_hex(3)}"
        if kind == "notebook":
            obj = manifests.notebook(self.catalog, t, o, wname, priority)
            create = lambda: self.apps.create_namespaced_stateful_set(ns, obj)  # noqa: E731
            read = lambda: self.apps.read_namespaced_stateful_set(wname, ns)  # noqa: E731
        else:
            obj = manifests.gpu_job(self.catalog, t, o, wname, priority, pods, duration)
            create = lambda: self.batch.create_namespaced_job(ns, obj)  # noqa: E731
            read = lambda: self.batch.read_namespaced_job(wname, ns)  # noqa: E731
        obj["metadata"]["labels"]["gpuaas.demo/origin"] = origin
        deadline = time.time() + 20
        while True:
            try:
                create()
                break
            except ApiException as e:
                # A same-named object from a just-reset scenario may still be terminating.
                if e.status != 409 or time.time() > deadline:
                    raise
                try:
                    if not read().metadata.deletion_timestamp:
                        raise
                except ApiException as e2:
                    if e2.status != 404:
                        raise
                time.sleep(1)
        self._cache = None
        return {"namespace": ns, "name": wname}

    def delete(self, ns: str, name: str, reason: str = "") -> None:
        if ns not in self.catalog.namespaces():
            raise PermissionError(f"namespace {ns} is not a demo tenant namespace")
        for fn in (self.batch.delete_namespaced_job, self.apps.delete_namespaced_stateful_set):
            try:
                fn(name, ns, propagation_policy="Background")
            except ApiException as e:
                if e.status != 404:
                    raise
        self._cache = None

    def reset(self) -> None:
        for ns in self.catalog.namespaces():
            for fn in (self.batch.delete_collection_namespaced_job,
                       self.apps.delete_collection_namespaced_stateful_set):
                try:
                    fn(ns, label_selector=f"{manifests.DEMO_LABEL}=true", propagation_policy="Background")
                except ApiException as e:
                    log.warning("reset %s: %s", ns, e.reason)
        self._cache = None

    # ------------------------------------------------------------- snapshot
    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            if self._cache and time.time() - self._cache[0] < 1.5:
                return self._cache[1]
            snap = self._build()
            self._cache = (time.time(), snap)
            return snap

    def _build(self) -> dict[str, Any]:
        now = time.time()
        slices = self._list_cluster(DRA, "resourceslices")
        classes = self._list_cluster(DRA, "deviceclasses")
        claims = self._list_ns(DRA, "resourceclaims")
        cqs = self._list_cluster(KUEUE, "clusterqueues")
        wls = self._list_ns(KUEUE, "workloads")

        pods: dict[tuple[str, str], Any] = {}
        jobs: list[Any] = []
        events: list[dict[str, Any]] = []
        for ns in self.catalog.namespaces():
            try:
                for p in self.core.list_namespaced_pod(ns).items:
                    pods[(ns, p.metadata.name)] = p
                jobs += self.batch.list_namespaced_job(ns).items
                jobs += self.apps.list_namespaced_stateful_set(ns).items
                for ev in self.core.list_namespaced_event(ns).items:
                    kind = ev.involved_object.kind
                    if kind not in ("Workload", "Job", "Pod", "ResourceClaim"):
                        continue
                    events.append({
                        "ts": _ts(ev.last_timestamp or ev.event_time or ev.metadata.creation_timestamp),
                        "type": ev.type, "reason": ev.reason,
                        "message": f"{kind} {ns}/{ev.involved_object.name}: {ev.message}",
                        "object": ev.involved_object.name})
            except ApiException as e:
                if e.status != 404:
                    log.warning("core list %s: %s", ns, e.reason)

        # ---- DRA devices
        claim_by_device: dict[tuple[str, str, str], str] = {}
        claim_rows = []
        for c in claims:
            md, st = c["metadata"], c.get("status", {})
            key = f"{md['namespace']}/{md['name']}"
            results = (st.get("allocation") or {}).get("devices", {}).get("results", []) or []
            for r in results:
                claim_by_device[(r.get("driver"), r.get("pool"), r.get("device"))] = key
            reserved = [r.get("name") for r in st.get("reservedFor", []) or []]
            pod = reserved[0] if reserved else None
            job = None
            if pod and (md["namespace"], pod) in pods:
                pl = pods[(md["namespace"], pod)].metadata.labels or {}
                job = pl.get("gpuaas.demo/workload") or pl.get("batch.kubernetes.io/job-name")
            req = (c.get("spec", {}).get("devices", {}).get("requests") or [{}])[0]
            dclass = (req.get("exactly") or {}).get("deviceClassName") or \
                ",".join(s.get("deviceClassName", "") for s in req.get("firstAvailable", []) or [])
            state = "allocated,reserved" if results and reserved else ("allocated" if results else "pending")
            claim_rows.append({
                "namespace": md["namespace"], "name": md["name"], "workload": job,
                "template": (md.get("annotations") or {}).get("resource.kubernetes.io/pod-claim-name", ""),
                "deviceClass": dclass,
                "device": ",".join(r.get("device", "") for r in results),
                "node": ",".join(sorted({r.get("pool", "") for r in results})),
                "driver": ",".join(sorted({r.get("driver", "") for r in results})),
                "pool": ",".join(sorted({r.get("pool", "") for r in results})),
                "pod": pod, "state": state, "created": _ts(md.get("creationTimestamp"))})

        devices, nodes = [], {}
        for s in slices:
            spec = s.get("spec", {})
            driver, pool = spec.get("driver"), spec.get("pool", {}).get("name")
            node = spec.get("nodeName") or pool
            for d in spec.get("devices", []) or []:
                attrs = {k.split("/")[-1]: _attr(v) for k, v in (d.get("attributes") or {}).items()}
                cap = {k.split("/")[-1]: (v or {}).get("value") for k, v in (d.get("capacity") or {}).items()}
                kind = attrs.get("type") or ("mig" if "mig" in d["name"] else "gpu")
                if driver != "gpu.nvidia.com" or kind not in ("gpu", "mig"):
                    continue  # skip compute-domain channels etc.
                parent = None
                if kind == "mig":
                    parent = d["name"].split("-mig")[0]
                devices.append({"name": d["name"], "node": node, "driver": driver, "kind": kind,
                                "parent": parent, "attributes": attrs, "capacity": cap,
                                "claim": claim_by_device.get((driver, pool, d["name"]))})
                n = nodes.setdefault(node, {"name": node, "instanceType": "", "devices": 0, "allocated": 0})
                n["devices"] += 1
                n["allocated"] += 1 if devices[-1]["claim"] else 0

        # ---- DeviceClasses (cluster) merged with catalog descriptions
        cat_dc = {d["name"]: d for d in self.catalog.device_classes}
        dcs = []
        for c in classes:
            name = c["metadata"]["name"]
            cel = " && ".join(sel.get("cel", {}).get("expression", "")
                              for sel in c.get("spec", {}).get("selectors", []) or [])
            base = cat_dc.get(name, {})
            dcs.append({"name": name, "tier": base.get("tier", "Driver"),
                        "description": base.get("description", "Provided by the DRA driver"),
                        "cel": cel or base.get("cel", "")})

        # ---- Kueue
        queues = []
        cq_by_name = {c["metadata"]["name"]: c for c in cqs}
        for q in self.catalog.queues:
            cq = cq_by_name.get(q["name"], {})
            usage: dict[str, dict[str, int]] = {}
            for fu in cq.get("status", {}).get("flavorsUsage", []) or []:
                for r in fu.get("resources", []) or []:
                    u = usage.setdefault(r["name"], {"used": 0, "borrowed": 0})
                    u["used"] += _qty_int(r.get("total", 0))
                    u["borrowed"] += _qty_int(r.get("borrowed", 0))
            nominal: dict[str, int] = {}
            limits: dict[str, Any] = {}
            for rg in cq.get("spec", {}).get("resourceGroups", []) or []:
                for fl in rg.get("flavors", []) or []:
                    for r in fl.get("resources", []) or []:
                        nominal[r["name"]] = nominal.get(r["name"], 0) + _qty_int(r.get("nominalQuota", 0))
                        if "borrowingLimit" in r:
                            limits[r["name"]] = _qty_int(r["borrowingLimit"])
            res = []
            for rname, spec in q["quota"].items():
                u = usage.get(rname, {"used": 0, "borrowed": 0})
                res.append({"resource": rname, "flavor": "default-flavor",
                            "nominal": nominal.get(rname, spec.get("nominal", 0)),
                            "borrowingLimit": limits.get(rname, spec.get("borrowingLimit")),
                            "used": u["used"], "borrowed": u["borrowed"]})
            st = cq.get("status", {})
            queues.append({"name": q["name"], "cohort": cq.get("spec", {}).get("cohortName", q["cohort"]),
                           "tenant": q["tenant"], "resources": res,
                           "pending": st.get("pendingWorkloads", 0),
                           "admitted": st.get("admittedWorkloads", 0),
                           "preemption": cq.get("spec", {}).get("preemption", q.get("preemption", {})),
                           "missing": not cq})

        # ---- Workloads (Kueue) + unmanaged demo Jobs (sandbox)
        workloads = []
        claims_by_job: dict[tuple[str, str], list[str]] = {}
        for c in claim_rows:
            if c["workload"]:
                claims_by_job.setdefault((c["namespace"], c["workload"]), []).append(
                    f"{c['namespace']}/{c['name']}")
        jobs_by_key = {(j.metadata.namespace, j.metadata.name): j for j in jobs}
        seen_jobs = set()
        for w in wls:
            md, spec, st = w["metadata"], w.get("spec", {}), w.get("status", {})
            owner = next((o["name"] for o in md.get("ownerReferences", []) or []
                          if o.get("kind") in ("Job", "StatefulSet")),
                         md["name"])
            seen_jobs.add((md["namespace"], owner))
            job = jobs_by_key.get((md["namespace"], owner))
            labels = (job.metadata.labels or {}) if job else {}
            tenant = self.catalog.tenant_by_ns(md["namespace"]) or {}
            status, reason = "Pending", ""
            fin, adm, ev, qr = (_cond(w, "Finished"), _cond(w, "Admitted"),
                                _cond(w, "Evicted"), _cond(w, "QuotaReserved"))
            if fin and fin.get("status") == "True":
                status, reason = "Finished", fin.get("message", "")
            elif adm and adm.get("status") == "True":
                status, reason = "Admitted", adm.get("message", "")
            else:
                reason = (qr or {}).get("message") or (ev or {}).get("message") or "Waiting for quota"
                if ev and ev.get("status") == "True":
                    reason = f"Evicted: {ev.get('message', '')}"
            pod_count = sum(ps.get("count", 1) for ps in spec.get("podSets", []) or [])
            offering = labels.get("gpuaas.demo/offering", "")
            try:
                oname = self.catalog.offering(offering)["displayName"] if offering else "—"
            except KeyError:
                oname = offering
            workloads.append({
                "namespace": md["namespace"], "name": owner, "tenant": tenant.get("id", ""),
                "queue": (st.get("admission") or {}).get("clusterQueue") or tenant.get("clusterQueue", ""),
                "offering": offering, "offeringName": oname,
                "priority": (job.spec.template.spec.priority_class_name if job else None)
                            or spec.get("priorityClassName") or (spec.get("priorityClassRef") or {}).get("name", ""),
                "pods": pod_count,
                "status": status, "reason": reason, "borrowed": 0,
                "evictions": (st.get("requeueState") or {}).get("count", 0),
                "claims": claims_by_job.get((md["namespace"], owner), []),
                "age": int(now - _ts(md.get("creationTimestamp"))), "remaining": None,
                "origin": labels.get("gpuaas.demo/origin", "cli"),
                "kind": labels.get("gpuaas.demo/kind", "job")})

        for (ns, jname), j in jobs_by_key.items():
            if (ns, jname) in seen_jobs or not (j.metadata.labels or {}).get(manifests.DEMO_LABEL):
                continue
            tenant = self.catalog.tenant_by_ns(ns) or {}
            jp = [p for (pns, _), p in pods.items()
                  if pns == ns and (p.metadata.labels or {}).get("gpuaas.demo/workload",
                                                                  (p.metadata.labels or {}).get("batch.kubernetes.io/job-name")) == jname]
            st = j.status
            if st and (st.succeeded or 0) >= (j.spec.completions or 1):
                status, reason = "Finished", "Job completed"
            elif jp and all(p.status.phase in ("Running", "Succeeded") for p in jp):
                status, reason = "Admitted", "Scheduled by kube-scheduler (no Kueue)"
            else:
                status = "Pending"
                msgs = [c.message for p in jp for c in (p.status.conditions or [])
                        if c.type == "PodScheduled" and c.status == "False" and c.message]
                reason = msgs[0] if msgs else "Pod pending"
            labels = j.metadata.labels or {}
            offering = labels.get("gpuaas.demo/offering", "")
            try:
                oname = self.catalog.offering(offering)["displayName"]
            except KeyError:
                oname = offering
            workloads.append({
                "namespace": ns, "name": jname, "tenant": tenant.get("id", ""), "queue": "—",
                "offering": offering, "offeringName": oname,
                "priority": j.spec.template.spec.priority_class_name or "",
                "pods": j.spec.parallelism or 1, "status": status, "reason": reason,
                "borrowed": 0, "evictions": 0, "claims": claims_by_job.get((ns, jname), []),
                "age": int(now - _ts(j.metadata.creation_timestamp)), "remaining": None,
                "origin": labels.get("gpuaas.demo/origin", "cli"),
                "kind": labels.get("gpuaas.demo/kind", "job")})

        workloads.sort(key=lambda w: w["age"])
        events.sort(key=lambda e: e["ts"], reverse=True)
        return {
            "mode": self.mode, "cluster": self._cluster_info,
            "nodes": sorted(nodes.values(), key=lambda n: n["name"]),
            "devices": sorted(devices, key=lambda d: (d["node"], d["name"])),
            "deviceClasses": sorted(dcs, key=lambda d: (d["tier"] == "Driver", d["name"])),
            "claims": sorted(claim_rows, key=lambda c: c["created"]),
            "queues": queues, "workloads": workloads, "events": events[:80],
            "ts": now, "generated": datetime.now(timezone.utc).isoformat(),
        }
