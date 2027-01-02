"""pyproject.toml extras must cover every Python package the bundled extensions declare, so a routine `uv sync`
keeps them installed (uv removes anything outside the lock)."""
import re
import tomllib

from conftest import ROOT


def _name(spec: str) -> str:
    return re.split(r"[<>=!~;\[ ]", spec.strip(), maxsplit=1)[0].lower().replace("_", "-")


def test_extras_cover_bundled_extension_dependencies():
    py = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    extras = py["project"]["optional-dependencies"]
    covered = {_name(s) for s in extras["extensions"]} | {_name(s) for s in extras["torch"]}
    needed = set()
    for toml in (ROOT / "extensions").glob("*/quanta.toml"):
        ext = tomllib.loads(toml.read_text(encoding="utf-8"))["extension"]
        needed |= {_name(s) for s in ext.get("python_dependencies", [])}
    # hidapi and pyusb are optional inside quanta.usb (not in its manifest) but are part of the extras for completeness
    assert not (needed - covered), f"extension dependencies missing from pyproject extras: {sorted(needed - covered)}"


def test_default_group_installs_extension_packages_and_torch_is_opt_in_cpu_index():
    py = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert "extensions" in py["tool"]["uv"]["default-groups"]
    assert "torch" not in py["tool"]["uv"]["default-groups"]
    src = py["tool"]["uv"]["sources"]["torch"]
    assert all(s["index"] == "pytorch-cpu" for s in src)  # CPU is the baseline; no accelerator is required
    assert not any("cuda" in i["url"].lower() or "rocm" in i["url"].lower() for i in py["tool"]["uv"]["index"])
