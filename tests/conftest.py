from __future__ import annotations

import importlib.util
import textwrap
from pathlib import Path

import pytest

from quanta.app import Quanta
from quanta.graph.model import Workflow

ROOT = Path(__file__).resolve().parent.parent
DEMO_EXTENSIONS = ROOT / "extensions"


# Test modules that need an optional package. Without it the module is not collected (and the header says so) instead
# of erroring at import; install the packages with `uv sync --extra torch` / the default extension group.
_NEEDS = {"torch": "test_torch_*.py", "pyarrow": "test_parquet_extension.py test_market_*.py"}
collect_ignore_glob = []
_MISSING = []
for _pkg, _globs in _NEEDS.items():
    if importlib.util.find_spec(_pkg) is None:
        _MISSING.append(_pkg)
        collect_ignore_glob.extend(_globs.split())


def pytest_report_header(config):
    if _MISSING:
        return f"optional packages missing, their test modules are skipped: {', '.join(_MISSING)}"


@pytest.fixture
def app(tmp_path) -> Quanta:
    q = Quanta([DEMO_EXTENSIONS], data_dir=tmp_path / ".quanta")
    q.load_extensions()
    return q


def wf(nodes: list[tuple], connections: list[tuple], **kw) -> Workflow:
    """nodes: (id, type_suffix, params[, extra]); connections: ("src.port", "dst.port")."""
    ns = []
    for n in nodes:
        nid, t, params = n[0], n[1], (n[2] if len(n) > 2 else {})
        extra = n[3] if len(n) > 3 else {}
        ns.append({"id": nid, "type": t if "." in t else f"quanta.demo.{t}", "parameters": params, **extra})
    cs = []
    for i, (s, d) in enumerate(connections):
        sn, sp = s.split(".")
        dn, dp = d.split(".")
        cs.append({"id": f"c{i}", "source": {"node": sn, "port": sp}, "target": {"node": dn, "port": dp}})
    return Workflow.model_validate({"nodes": ns, "connections": cs, **kw})


def make_extension(root: Path, dirname: str, ext_id: str, code: str, extra_manifest: str = "",
                   version: str = "0.1.0") -> Path:
    d = root / dirname
    d.mkdir(parents=True)
    (d / "quanta.toml").write_text(textwrap.dedent(f"""
        [extension]
        id = "{ext_id}"
        name = "{ext_id}"
        version = "{version}"
        quanta = ">=0.1"
        """) + textwrap.dedent(extra_manifest), encoding="utf-8")
    (d / "__init__.py").write_text(textwrap.dedent(code), encoding="utf-8")
    return d
