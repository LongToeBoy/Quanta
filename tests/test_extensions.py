from quanta.app import Quanta

from conftest import DEMO_EXTENSIONS, make_extension, wf

GOOD = """
from quanta.sdk import Node, Input, Output, TypeDef

class Square(Node):
    identifier = "acme.tools.square"
    inputs = {"x": Input("core.float")}
    outputs = {"y": Output("core.float")}
    def process(self, inputs, context):
        return {"y": inputs["x"] ** 2}

class MakeWidget(Node):
    identifier = "acme.tools.make_widget"
    outputs = {"w": Output("acme.tools.widget")}
    def process(self, inputs, context):
        return {"w": {"name": "w"}}

def register(api):
    api.register_type(TypeDef("acme.tools.widget", "Widget", color="#123456", validator=lambda v: isinstance(v, dict)))
    api.register_nodes(Square, MakeWidget)
"""


def test_demo_extension_discovered_and_registered(app):
    rec = app.extensions.records["quanta.demo"]
    assert rec.status == "loaded", rec.error
    assert "quanta.demo.display" in app.nodes
    assert app.nodes.owner("quanta.demo.display") == "quanta.demo"
    # the demo arithmetic nodes moved to quanta-math; their old ids remain as aliases
    assert app.nodes.canonical("quanta.demo.add") == "quanta.math.add"


def test_third_party_extension_adds_nodes_and_types(tmp_path):
    make_extension(tmp_path, "acme", "acme.tools", GOOD)
    q = Quanta([DEMO_EXTENSIONS, tmp_path], data_dir=tmp_path / ".q")
    q.load_extensions()
    assert q.extensions.records["acme.tools"].status == "loaded"
    assert "acme.tools.widget" in q.types
    w = wf([("c", "constant", {"value": 3.0}), ("sq", "acme.tools.square", {})], [("c.value", "sq.x")])
    res = q.run_sync(w)
    assert res.status == "completed" and res.output("sq", "y") == 9.0


def test_broken_extension_does_not_block_others(tmp_path):
    make_extension(tmp_path, "broken", "broken.ext", "raise RuntimeError('boom at import')\n")
    make_extension(tmp_path, "badreg", "badreg.ext", "def register(api):\n    raise ValueError('nope')\n")
    (tmp_path / "badtoml").mkdir()
    (tmp_path / "badtoml" / "quanta.toml").write_text("this is = = not toml", encoding="utf-8")
    make_extension(tmp_path, "acme", "acme.tools", GOOD)
    q = Quanta([tmp_path], data_dir=tmp_path / ".q")
    q.load_extensions()
    r = q.extensions.records
    assert r["broken.ext"].status == "failed" and "boom at import" in r["broken.ext"].error
    assert r["broken.ext"].traceback
    assert r["badreg.ext"].status == "failed"
    assert r["badtoml"].status == "failed" and "TOML" in r["badtoml"].error
    assert r["acme.tools"].status == "loaded"


def test_failed_registration_is_rolled_back(tmp_path):
    code = """
from quanta.sdk import Node, Output, TypeDef
class Ok(Node):
    identifier = "half.ext.ok"
    outputs = {"v": Output("core.float")}
    def process(self, i, c): return {"v": 1.0}
class Bad(Node):
    identifier = "other.namespace.bad"
    def process(self, i, c): return {}
def register(api):
    api.register_type(TypeDef("half.ext.t", "T"))
    api.register_nodes(Ok, Bad)
"""
    make_extension(tmp_path, "half", "half.ext", code)
    q = Quanta([tmp_path], data_dir=tmp_path / ".q")
    q.load_extensions()
    rec = q.extensions.records["half.ext"]
    assert rec.status == "failed" and "must start with the extension id" in rec.error
    assert "half.ext.ok" not in q.nodes and "half.ext.t" not in q.types


def test_incompatible_core_version_and_disabled(tmp_path):
    make_extension(tmp_path, "future", "future.ext", "def register(api): pass\n",
                   extra_manifest='')
    (tmp_path / "future" / "quanta.toml").write_text(
        '[extension]\nid="future.ext"\nname="f"\nversion="1.0.0"\nquanta=">=9.0"\n', encoding="utf-8")
    make_extension(tmp_path, "acme", "acme.tools", GOOD)
    q = Quanta([tmp_path], disabled={"acme.tools"}, data_dir=tmp_path / ".q")
    q.load_extensions()
    assert q.extensions.records["future.ext"].status == "incompatible"
    assert q.extensions.records["acme.tools"].status == "disabled"
    assert "acme.tools.square" not in q.nodes


def test_extension_dependencies(tmp_path):
    make_extension(tmp_path, "zbase", "base.ext", """
from quanta.sdk import TypeDef
def register(api):
    api.register_type(TypeDef("base.ext.thing", "Thing"))
""")
    make_extension(tmp_path, "auser", "user.ext", """
from quanta.sdk import Node, Input
class Use(Node):
    identifier = "user.ext.use"
    inputs = {"t": Input("base.ext.thing")}
    def process(self, i, c): return {}
def register(api):
    api.register_node(Use)
""", extra_manifest='requires = { "base.ext" = ">=0.1" }\n')
    make_extension(tmp_path, "orphan", "orphan.ext", "def register(api): pass\n",
                   extra_manifest='requires = { "missing.ext" = "" }\npython_dependencies = []\n')
    make_extension(tmp_path, "pydep", "pydep.ext", "def register(api): pass\n",
                   extra_manifest='python_dependencies = ["surely-not-installed-pkg-xyz>=1"]\n')
    q = Quanta([tmp_path], data_dir=tmp_path / ".q")
    q.load_extensions()
    r = q.extensions.records
    assert r["user.ext"].status == "loaded", r["user.ext"].error  # loaded after base despite name order
    assert r["orphan.ext"].status == "missing_dependency"
    assert r["pydep.ext"].status == "missing_dependency" and "surely-not-installed" in r["pydep.ext"].error
