"""GPUaaS Control Center — FastAPI backend.

MODE=simulation (default when no cluster is reachable) runs an in-memory model;
MODE=live talks to the OpenShift API with the pod's ServiceAccount (or your
kubeconfig when run locally). MODE=auto picks live if a cluster is reachable.
"""
from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any, Literal

import yaml
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

import manifests
from catalog import Catalog, profile_dir

logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"))
log = logging.getLogger("gpuaas")

BASE = Path(__file__).resolve().parent.parent
STATIC = Path(os.environ.get("STATIC_DIR", BASE / "static"))
SCENARIOS_PATH = Path(os.environ.get("SCENARIOS_PATH") or profile_dir() / "scenarios.yaml")

catalog = Catalog()
with open(SCENARIOS_PATH, encoding="utf-8") as f:
    scenarios: list[dict[str, Any]] = yaml.safe_load(f)["scenarios"]


def _make_backend():
    mode = os.environ.get("MODE", "auto").lower()
    if mode in ("live", "auto"):
        try:
            from live import LiveCluster
            backend = LiveCluster(catalog)
            backend.co.get_api_resources("resource.k8s.io", "v1")
            log.info("running in LIVE mode")
            return backend
        except Exception as e:  # noqa: BLE001
            if mode == "live":
                raise
            log.warning("no cluster reachable (%s) — falling back to simulation", e)
    from sim import SimCluster
    log.info("running in SIMULATION mode")
    return SimCluster(catalog, speed=float(os.environ.get("SIM_SPEED", catalog.sim_speed)))


backend = _make_backend()
app = FastAPI(title="GPUaaS Control Center", version="1.0.0")


class SubmitRequest(BaseModel):
    tenant: str
    offering: str
    priority: str = "gpuaas-standard"
    pods: int = Field(1, ge=1, le=16)
    duration: int = Field(120, ge=10, le=86400)
    name: str | None = Field(None, pattern=r"^[a-z0-9]([-a-z0-9]{0,40}[a-z0-9])?$")
    kind: Literal["job", "notebook"] = "job"


@app.get("/healthz", response_class=PlainTextResponse)
def healthz() -> str:
    return "ok"


@app.get("/api/catalog")
def get_catalog() -> dict[str, Any]:
    return catalog.public() | {"mode": backend.mode}


@app.get("/api/state")
def get_state() -> dict[str, Any]:
    return backend.snapshot()


def _submit(req: SubmitRequest, origin: str = "portal") -> dict[str, Any]:
    try:
        return backend.submit(req.tenant, req.offering, req.priority, req.pods, req.duration,
                              name=req.name, origin=origin, kind=req.kind)
    except PermissionError as e:
        raise HTTPException(403, str(e)) from e
    except KeyError as e:
        raise HTTPException(400, str(e)) from e
    except Exception as e:  # noqa: BLE001 — surface API errors to the presenter
        status = getattr(e, "status", None)
        if status == 409:
            raise HTTPException(409, f"{req.name} already exists — reset the demo first") from e
        log.exception("submit failed")
        raise HTTPException(500, getattr(e, "reason", None) or str(e)) from e


@app.post("/api/workloads")
def submit(req: SubmitRequest) -> dict[str, Any]:
    return _submit(req)


@app.delete("/api/workloads/{namespace}/{name}")
def delete(namespace: str, name: str) -> dict[str, str]:
    try:
        backend.delete(namespace, name)
    except PermissionError as e:
        raise HTTPException(403, str(e)) from e
    return {"deleted": f"{namespace}/{name}"}


@app.post("/api/reset")
def reset() -> dict[str, str]:
    backend.reset()
    return {"status": "reset"}


@app.post("/api/preview")
def preview(req: SubmitRequest) -> PlainTextResponse:
    """The exact YAML the portal would apply for this request."""
    try:
        t, o = catalog.tenant(req.tenant), catalog.offering(req.offering)
    except KeyError as e:
        raise HTTPException(400, str(e)) from e
    if req.kind == "notebook":
        wl = manifests.notebook(catalog, t, o, req.name or "nb-xxxxx", req.priority)
    else:
        wl = manifests.gpu_job(catalog, t, o, req.name or f"{o['short']}-xxxxx",
                               req.priority, req.pods, req.duration)
    docs = [manifests.claim_template(catalog, o, t["namespace"]), wl]
    return PlainTextResponse(yaml.safe_dump_all(docs, sort_keys=False, width=120))


@app.get("/api/scenarios")
def get_scenarios() -> list[dict[str, Any]]:
    return scenarios


@app.post("/api/scenarios/{sid}/steps/{idx}")
def run_step(sid: str, idx: int) -> dict[str, Any]:
    sc = next((s for s in scenarios if s["id"] == sid), None)
    if not sc or not 0 <= idx < len(sc["steps"]):
        raise HTTPException(404, "unknown scenario step")
    results: list[str] = []
    for action in sc["steps"][idx].get("actions", []) or []:
        if action.get("reset"):
            backend.reset()
            results.append("Demo environment reset")
        elif "submit" in action:
            a = dict(action["submit"])
            count, expect_error = a.pop("count", 1), a.pop("expectError", False)
            base = a.pop("name", None)
            for i in range(count):
                name = (f"{base}-{i + 1}" if count > 1 else base) if base else None
                try:
                    r = _submit(SubmitRequest(**a, name=name), origin="scenario")
                    results.append(f"Submitted {r['namespace']}/{r['name']}")
                except HTTPException as e:
                    if expect_error:
                        results.append(f"Refused as expected: {e.detail}")
                    else:
                        results.append(f"Error: {e.detail}")
        elif "delete" in action or "cull" in action:
            cull = "cull" in action
            d = action["cull" if cull else "delete"]
            ns = catalog.tenant(d["tenant"])["namespace"]
            for w in backend.snapshot()["workloads"]:
                if w["namespace"] == ns and w["name"].startswith(d["namePrefix"]):
                    backend.delete(ns, w["name"], reason="cull" if cull else "")
                    results.append(f"{'Culled idle workbench' if cull else 'Deleted'} {ns}/{w['name']}")
    return {"results": results}


@app.get("/")
def index() -> FileResponse:
    return FileResponse(STATIC / "index.html")


app.mount("/static", StaticFiles(directory=STATIC), name="static")
