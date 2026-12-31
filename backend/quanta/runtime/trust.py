"""Trust for workflows that contain code-executing nodes.

QUANTA does not sandbox user code. A node whose class sets ``executes_code`` only runs when its
exact content (type, parameters, interface) has been trusted, so opening a workflow from someone
else never runs its code without an explicit decision. Trust is recorded per content
fingerprint: editing the code makes it untrusted again until it is approved.
"""
from __future__ import annotations

import hashlib
import json
import os
import threading
from pathlib import Path


def fingerprint(inst) -> str:
    blob = json.dumps({"type": inst.type, "parameters": inst.parameters, "interface": inst.interface},
                      sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def code_nodes(workflow, nodes) -> list:
    """Enabled instances whose node class executes user code."""
    from quanta.graph.subgraph import flatten
    out = []
    for inst in flatten(workflow).workflow.nodes:  # code inside subgraphs counts too
        cls = nodes.get(inst.type)
        if cls is not None and cls.executes_code and not inst.disabled:
            out.append(inst)
    return out


class TrustStore:
    """Fingerprints of trusted code nodes. ``path=None`` keeps trust in memory only."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = Path(path) if path else None
        self._lock = threading.Lock()
        self._trusted: set[str] = set()
        if self.path and self.path.exists():
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
                self._trusted = {h for h in data.get("trusted", []) if isinstance(h, str)}
            except (OSError, ValueError):
                self._trusted = set()

    def is_trusted(self, inst) -> bool:
        return fingerprint(inst) in self._trusted

    def untrusted(self, workflow, nodes) -> list:
        return [i for i in code_nodes(workflow, nodes) if not self.is_trusted(i)]

    def trust(self, instances) -> list[str]:
        hashes = [fingerprint(i) for i in instances]
        with self._lock:
            self._trusted.update(hashes)
            self._save()
        return hashes

    def revoke_all(self) -> None:
        with self._lock:
            self._trusted.clear()
            self._save()

    def _save(self) -> None:
        if not self.path:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"trusted": sorted(self._trusted)}, indent=1), encoding="utf-8")
        os.replace(tmp, self.path)
