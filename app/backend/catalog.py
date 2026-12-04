"""Loads a profile's catalog.yaml and offers lookup helpers.

Profiles live in app/config/profiles/<name>/{catalog,scenarios}.yaml and are
selected with GPUAAS_PROFILE (default: reference). CATALOG_PATH overrides.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import yaml

PROFILES = Path(__file__).resolve().parent.parent / "config" / "profiles"


def profile_dir(profile: str | None = None) -> Path:
    name = profile or os.environ.get("GPUAAS_PROFILE", "reference")
    d = PROFILES / name
    if not d.is_dir():
        raise FileNotFoundError(f"unknown profile '{name}' (have: {', '.join(sorted(p.name for p in PROFILES.iterdir()))})")
    return d


class Catalog:
    def __init__(self, path: str | os.PathLike | None = None):
        path = Path(path or os.environ.get("CATALOG_PATH") or profile_dir() / "catalog.yaml")
        with open(path, encoding="utf-8") as f:
            self.raw: dict[str, Any] = yaml.safe_load(f)
        self.cluster = self.raw["cluster"]
        self.settings = self.raw.get("settings", {})
        self.priorities = self.raw["priorities"]
        self.device_classes = self.raw["deviceClasses"]
        self.offerings = self.raw["offerings"]
        self.tenants = self.raw["tenants"]
        self.queues = self.raw["queues"]
        sim = self.raw.get("simulation", {})
        self.sim_nodes = sim.get("nodes", [])
        self.sim_speed = float(sim.get("speed", 1.0))
        self.sim_cluster = {**self.cluster, "name": self.cluster["name"] + " (simulated)"}

    @staticmethod
    def _find(items: list[dict[str, Any]], key: str, value: str, what: str) -> dict[str, Any]:
        for i in items:
            if i.get(key) == value:
                return i
        raise KeyError(f"unknown {what}: {value}")

    def offering(self, oid: str) -> dict[str, Any]:
        return self._find(self.offerings, "id", oid, "offering")

    def tenant(self, tid: str) -> dict[str, Any]:
        return self._find(self.tenants, "id", tid, "tenant")

    def tenant_by_ns(self, ns: str) -> dict[str, Any] | None:
        return next((t for t in self.tenants if t["namespace"] == ns), None)

    def queue(self, name: str) -> dict[str, Any]:
        return self._find(self.queues, "name", name, "queue")

    def priority(self, name: str) -> dict[str, Any]:
        return self._find(self.priorities, "name", name, "priority")

    def device_class(self, name: str) -> dict[str, Any]:
        return self._find(self.device_classes, "name", name, "device class")

    def namespaces(self) -> list[str]:
        return [t["namespace"] for t in self.tenants]

    def public(self) -> dict[str, Any]:
        """Catalog subset exposed to the UI."""
        return {k: self.raw[k] for k in
                ("cluster", "priorities", "deviceClasses", "offerings", "tenants", "queues")} | {
            "settings": self.settings}
