"""The shipped integration example: String URL -> Realtime Clock -> HTTP -> Python Code -> Display,
with HTTP + Code wrapped in a subgraph and reused as a composite. Uses the local test HTTP server."""
import pytest

from quanta.graph import load_workflow
from quanta.graph.subgraph import expand_subgraph

from conftest import ROOT
from http_server import LocalServer

EXAMPLE = ROOT / "workflows" / "example-http-price-feed.json"


@pytest.fixture
def server():
    with LocalServer() as s:
        yield s


def example(server, ticks=3):
    w = load_workflow(EXAMPLE)
    w.node("url").parameters["value"] = server.url + "/counter"
    w.node("clock").parameters.update({"rate": 50.0, "count": ticks})
    return w


def test_example_is_valid_and_uses_a_subgraph(app):
    w = load_workflow(EXAMPLE)
    assert app.validate(w).ok
    assert [n.type for n in w.nodes if n.type == "core.subgraph"] == ["core.subgraph"]
    assert set(w.requirements.extensions) >= {"quanta.string", "quanta.http", "quanta.code", "quanta.timing"}


def test_example_needs_trust_then_runs(app, server):
    from quanta.engine import UntrustedCode
    w = example(server)
    with pytest.raises(UntrustedCode):
        app.run_sync(w)
    res = app.run_sync(w, retain_all=True, trust_code=True)
    assert res.status == "completed", res.reason
    # /counter returns price 100 + n: the average of 101, 102, 103
    assert res.output("price_feed/average", "result") == 102.0
    assert res.nodes["price_feed/fetch"].executions == 3


def test_example_flat_and_subgraph_agree(app, server):
    w = example(server)
    sub = app.run_sync(w, retain_all=True, trust_code=True)
    flat = app.run_sync(expand_subgraph(example(server), "price_feed"), retain_all=True, trust_code=True)
    assert sub.status == flat.status == "completed"
    # same server counter: the subgraph run sees prices 101..103, the flat run 104..106
    assert sub.output("price_feed/average", "result") == 102.0 and flat.output("average", "result") == 105.0
    assert sub.nodes["price_feed/fetch"].executions == flat.nodes["fetch"].executions == 3


def test_example_subgraph_as_composite(app, server):
    w = example(server)
    app.composites.save(w, "sg_price_feed", composite_id="price-feed", version="1.0.0")
    fresh = load_workflow(EXAMPLE)
    fresh.node("url").parameters["value"] = server.url + "/counter"
    fresh.node("clock").parameters.update({"rate": 50.0, "count": 2})
    conns = [c for c in fresh.connections if "price_feed" not in (c.source.node, c.target.node)]
    old = [c for c in fresh.connections if "price_feed" in (c.source.node, c.target.node)]
    fresh.nodes = [n for n in fresh.nodes if n.id != "price_feed"]
    fresh.subgraphs = {}
    fresh, key, nid = app.composites.instantiate(fresh, "price-feed")
    for c in old:
        c = c.model_copy(deep=True)
        if c.source.node == "price_feed":
            c.source.node = nid
        if c.target.node == "price_feed":
            c.target.node = nid
        conns.append(c)
    fresh.connections = conns
    assert app.validate(fresh).ok, app.validate(fresh).to_dict()
    res = app.run_sync(fresh, retain_all=True, trust_code=True)
    assert res.status == "completed" and res.output(f"{nid}/average", "result") == 101.5
