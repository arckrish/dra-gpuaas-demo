"""Storylines of profile l40s-4x (4 nodes × 1 L40S) against the simulator."""
import importlib.util
import os
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

BACKEND = Path(__file__).resolve().parent.parent / "backend"
sys.path.insert(0, str(BACKEND))
os.environ["MODE"] = "simulation"
_prev = os.environ.get("GPUAAS_PROFILE")
os.environ["GPUAAS_PROFILE"] = "l40s-4x"
_spec = importlib.util.spec_from_file_location("main_l40s", BACKEND / "main.py")
m = importlib.util.module_from_spec(_spec)
sys.modules["main_l40s"] = m
_spec.loader.exec_module(m)
if _prev is None:
    os.environ.pop("GPUAAS_PROFILE")
else:
    os.environ["GPUAAS_PROFILE"] = _prev
client = TestClient(m.app)
RES = "nvidia.com/gpu-l40s"


def run(sid, upto=None):
    sc = next(s for s in m.scenarios if s["id"] == sid)
    out = []
    for i in range(len(sc["steps"]) if upto is None else upto):
        r = client.post(f"/api/scenarios/{sid}/steps/{i}")
        assert r.status_code == 200, r.text
        out.append(r.json()["results"])
    return out


def wl(prefix, status=None):
    with m.backend.lock:
        m.backend._schedule()
    return [w for w in client.get("/api/state").json()["workloads"]
            if w["name"].startswith(prefix) and (status is None or w["status"] == status)]


def quota(name):
    q = next(q for q in client.get("/api/state").json()["queues"] if q["name"] == name)
    return next(r for r in q["resources"] if r["resource"] == RES)


@pytest.fixture(autouse=True)
def clean():
    client.post("/api/reset")


def test_inventory():
    s = client.get("/api/state").json()
    assert len(s["devices"]) == 4 and len(s["nodes"]) == 4
    assert all(d["attributes"]["productName"] == "NVIDIA L40S" for d in s["devices"])


def test_lifecycle_and_tiers():
    run("lifecycle")
    assert wl("alice-chatbot", "Admitted")
    res = run("tiers")
    assert any("Refused as expected" in r for r in res[1])


def test_borrowing():
    run("borrowing")
    assert len(wl("charlie-exp", "Admitted")) == 3
    pend = wl("charlie-more", "Pending")
    assert len(pend) == 1 and "borrowingLimit" in pend[0]["reason"]
    assert quota("research-cq")["borrowed"] == 2


def test_reclaim():
    run("reclaim")
    assert wl("diana-prep", "Admitted") and wl("bob-nb", "Admitted")
    assert len(wl("charlie-exp", "Admitted")) == 2
    assert sum(w["evictions"] for w in wl("charlie-exp")) == 1


def test_priority():
    run("priority")
    assert wl("alice-prod", "Admitted")
    dev = wl("alice-dev")[0]
    assert dev["status"] == "Pending" and dev["evictions"] == 1


def test_gang():
    run("gang", upto=2)
    g = wl("diana-llm-train")[0]
    assert g["status"] == "Pending" and not g["claims"]
    client.post("/api/scenarios/gang/steps/2")
    g = wl("diana-llm-train")[0]
    assert g["status"] == "Admitted" and len(g["claims"]) == 4


def test_first_available_falls_back():
    run("firstavailable")
    claims = [c for c in client.get("/api/state").json()["claims"] if c["namespace"] == "dra-sandbox"]
    assert len(claims) == 4 and {c["deviceClass"] for c in claims} == {"gpuaas-large-memory"}
    assert len(wl("portable-extra", "Pending")) == 2


def test_idle_notebook_culled():
    run("idle-notebook", upto=1)
    assert wl("bob-notebook", "Admitted")[0]["kind"] == "notebook"
    assert len([w for w in wl("") if w["status"] == "Admitted"]) == 4
    client.post("/api/scenarios/idle-notebook/steps/1")
    assert wl("bob-train", "Pending") and wl("bob-notebook", "Admitted")
    client.post("/api/scenarios/idle-notebook/steps/2")
    assert not wl("bob-notebook")
    assert wl("bob-train", "Admitted")
