"""Minimal secret store. Workflows hold secret *names*; values never go in workflow files.

Lookup order: environment variable QUANTA_SECRET_<NAME>, then <data_dir>/secrets.json.
The JSON file is plaintext on local disk; this is a documented limitation.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path


class SecretNotFound(KeyError):
    pass


class SecretStore:
    def __init__(self, path: Path | None = None) -> None:
        self.path = path

    @staticmethod
    def _env_name(name: str) -> str:
        return "QUANTA_SECRET_" + re.sub(r"[^A-Za-z0-9]", "_", name).upper()

    def _file(self) -> dict:
        if self.path is None or not self.path.exists():
            return {}
        return json.loads(self.path.read_text(encoding="utf-8"))

    def get(self, name: str) -> str:
        env = os.environ.get(self._env_name(name))
        if env is not None:
            return env
        data = self._file()
        if name in data:
            return data[name]
        raise SecretNotFound(f"secret '{name}' is not configured (set {self._env_name(name)})")

    def names(self) -> list[str]:
        return sorted(self._file())

    def set(self, name: str, value: str) -> None:
        if self.path is None:
            raise RuntimeError("no secrets file configured")
        data = self._file()
        data[name] = value
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(data, indent=2), encoding="utf-8")
