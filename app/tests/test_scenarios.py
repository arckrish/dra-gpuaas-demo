"""Runs every guided scenario against the simulator and checks the outcomes
the presenter narrates. Run: MODE=simulation pytest app/tests"""
import os
import sys
from pathlib import Path

os.environ["MODE"] = "simulation"
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import main  # noqa: E402

client = TestClient(main.app)


def run(sid):
    sc = next(s for s in main.scenarios if s["id"] == sid)
    out = []
    for i in range(len(sc["steps"])):
        r = client.post(f"/api/scenarios/{sid}/steps/{i}")
        assert r.status_code == 200, r.text
        out.append(r.json()["results"])
    return out


def state():
    with main.backend.lock:
        main.backend._schedule()
    return client.get("/api/state").json()


def wl(prefix, status=None):
    return [w for w in state()["workloads"] if w["name"].startswith(prefix)
            and (status is None or w["status"] == status)]


def queue(name, res):
    q = next(q for q in state()["queues"] if q["name"] == name)
    return next(r for r in q["resources"] if r["resource"] == res)


@pytest.fixture(autouse=True)
def clean():
    client.post("/api/reset")
    yield


def test_inventory():
    s = state()
    assert len(s["devices"]) == 4 + 14 + 4
    assert {d["kind"] for d in s["devices"]} == {"gpu", "mig"}
    assert not any(d["claim"] for d in s["devices"])


def test_lifecycle_claim_created():
    run("lifecycle")
    s = state()
    claims = [c for c in s["claims"] if c["workload"] == "alice-chatbot"]
    assert len(claims) == 1 and claims[0]["deviceClass"] == "gpuaas-l40s"
    dev = next(d for d in s["devices"] if d["name"] == claims[0]["device"] and d["node"] == claims[0]["node"])
    assert "L40S" in dev["attributes"]["productName"]


def test_tiers_refused():
    res = run("tiers")
    assert any("Refused as expected" in r for r in res[1])
    assert client.post("/api/workloads", json={"tenant": "research", "offering": "h100"}).status_code == 403


def test_borrowing():
    run("borrowing")
    assert len(wl("charlie-exp", "Admitted")) == 8
    assert len(wl("charlie-more", "Admitted")) == 2
    pending = wl("charlie-more", "Pending")
    assert len(pending) == 1 and "borrowingLimit" in pending[0]["reason"]
    q = queue("research-cq", "nvidia.com/mig-1g.10gb")
    assert q["used"] == 10 and q["borrowed"] == 6


def test_reclaim():
    run("reclaim")
    assert len(wl("diana-prep", "Admitted")) == 4
    assert len(wl("bob-nb", "Admitted")) == 4
    assert len(wl("charlie-exp", "Admitted")) == 6
    evicted = [w for w in wl("charlie-exp") if w["evictions"]]
    assert len(evicted) == 4 and all(w["status"] == "Pending" for w in evicted)


def test_priority():
    run("priority")
    assert wl("alice-prod", "Admitted")
    dev = wl("alice-dev")
    assert sorted(w["status"] for w in dev) == ["Admitted", "Pending"]
    assert sum(w["evictions"] for w in dev) == 1


def test_gang():
    sc = next(s for s in main.scenarios if s["id"] == "gang")
    client.post("/api/scenarios/gang/steps/0")
    client.post("/api/scenarios/gang/steps/1")
    g = wl("diana-llm-train")[0]
    assert g["status"] == "Pending" and not g["claims"]
    client.post("/api/scenarios/gang/steps/2")
    g = wl("diana-llm-train")[0]
    assert g["status"] == "Admitted" and len(g["claims"]) == 4
    assert len(sc["steps"]) == 3


def test_first_available():
    run("firstavailable")
    s = state()
    by_class = {}
    for c in s["claims"]:
        if c["namespace"] == "dra-sandbox":
            by_class[c["deviceClass"]] = by_class.get(c["deviceClass"], 0) + 1
    assert by_class == {"gpuaas-l40s": 4, "gpuaas-large-memory": 4}
    assert len(wl("portable-extra", "Pending")) == 2


def test_preview_yaml():
    r = client.post("/api/preview", json={"tenant": "training", "offering": "h100", "pods": 4})
    assert "resourceClaimTemplateName: gpuaas-h100" in r.text
    assert "kueue.x-k8s.io/queue-name: gpu-queue" in r.text
    assert "nvidia.com/gpu" not in r.text.replace("gpu.nvidia.com", "")


def _step(sid, i):
    r = client.post(f"/api/scenarios/{sid}/steps/{i}")
    assert r.status_code == 200, r.text
    return r.json()["results"]


def test_idle_notebook_culled():
    _step("idle-notebook", 0)
    nb = wl("bob-notebook", "Admitted")
    assert len(nb) == 1 and nb[0]["kind"] == "notebook" and nb[0]["remaining"] is None
    _step("idle-notebook", 1)
    assert wl("bob-train", "Pending")
    assert wl("bob-notebook", "Admitted"), "non-preemptive ds-cq must not evict the workbench"
    out = _step("idle-notebook", 2)
    assert any("Culled" in r for r in out)
    assert not wl("bob-notebook")
    assert wl("bob-train", "Admitted")


def test_preview_notebook_yaml():
    r = client.post("/api/preview", json={"tenant": "datascience", "offering": "l40s", "kind": "notebook"})
    assert "kind: StatefulSet" in r.text and "kueue.x-k8s.io/queue-name: gpu-queue" in r.text
