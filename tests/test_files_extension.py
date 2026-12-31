"""quanta.files: path resolution, I/O, management, destructive-node policy and watching."""
import asyncio
import os

import pytest

from conftest import wf
from nodekit import call
from quanta.sdk import NodeError


def test_write_read_text_and_binary(app, tmp_path):
    f = tmp_path / "a" / "t.txt"
    out = call(app, "quanta.files.write_text", {"text": "x\ny", "path": str(f)}, create_directories=True,
               newline="crlf")
    assert out["size"] == 4 and f.read_bytes() == b"x\r\ny"
    assert call(app, "quanta.files.read_text", path=str(f))["text"] == "x\ny"
    call(app, "quanta.files.append_text", {"text": "z"}, path=str(f))
    assert f.read_bytes().endswith(b"z\n")
    b = tmp_path / "b.bin"
    call(app, "quanta.files.write_binary", {"data": b"\x00\x01"}, path=str(b), if_exists="atomic")
    call(app, "quanta.files.append_binary", {"data": b"\x02"}, path=str(b))
    assert call(app, "quanta.files.read_binary", path=str(b))["data"] == b"\x00\x01\x02"
    with pytest.raises(NodeError, match="already exists"):
        call(app, "quanta.files.write_binary", {"data": b""}, path=str(b), if_exists="error")
    with pytest.raises(NodeError, match="more than max_size"):
        call(app, "quanta.files.read_binary", path=str(b), max_size=2)
    with pytest.raises(NodeError):
        call(app, "quanta.files.read_text", path=str(tmp_path / "missing.txt"))


def test_base_directory_setting(app, tmp_path):
    w = wf([("s", "quanta.string.constant", {"value": "hello"}),
            ("w", "quanta.files.write_text", {"path": "sub/out.txt", "create_directories": True})],
           [("s.value", "w.text")], settings={"files": {"base_directory": str(tmp_path)}})
    res = app.run_sync(w, retain_all=True)
    assert res.status == "completed", {k: v.error for k, v in res.nodes.items() if v.error}
    assert (tmp_path / "sub" / "out.txt").read_text() == "hello"
    assert os.path.samefile(res.output("w", "path"), tmp_path / "sub" / "out.txt")


def test_exists_info_list_create(app, tmp_path):
    (tmp_path / "d" / "e").mkdir(parents=True)
    for n in ("d/a.csv", "d/b.txt", "d/e/c.csv", "d/.hidden.csv"):
        (tmp_path / n).write_text("1")
    assert call(app, "quanta.files.exists", path=str(tmp_path / "d"))["is_dir"] is True
    assert call(app, "quanta.files.exists", path=str(tmp_path / "nope"))["exists"] is False
    info = call(app, "quanta.files.info", path=str(tmp_path / "d" / "a.csv"))
    assert info["size"] == 1 and info["suffix"] == ".csv" and info["modified"] > 0
    flat = call(app, "quanta.files.list_directory", path=str(tmp_path / "d"), pattern="*.csv")
    assert flat["names"] == ["a.csv"]
    deep = call(app, "quanta.files.list_directory", path=str(tmp_path / "d"), pattern="*.csv", recursive=True)
    assert deep["names"] == ["a.csv", "e/c.csv"]
    dirs = call(app, "quanta.files.list_directory", path=str(tmp_path / "d"), include="directories")
    assert dirs["names"] == ["e"]
    cut = call(app, "quanta.files.list_directory", path=str(tmp_path / "d"), recursive=True, max_entries=2)
    assert cut["count"] == 2 and cut["truncated"]
    made = call(app, "quanta.files.create_directory", path=str(tmp_path / "x" / "y"))
    assert made["created"] and (tmp_path / "x" / "y").is_dir()
    assert call(app, "quanta.files.create_directory", path=str(tmp_path / "x"))["created"] is False


def test_copy_move_delete(app, tmp_path):
    src = tmp_path / "s.txt"
    src.write_text("v")
    call(app, "quanta.files.copy", source=str(src), destination=str(tmp_path / "c.txt"))
    assert (tmp_path / "c.txt").read_text() == "v"
    with pytest.raises(NodeError, match="destination exists"):
        call(app, "quanta.files.copy", source=str(src), destination=str(tmp_path / "c.txt"))
    (tmp_path / "folder").mkdir()
    call(app, "quanta.files.copy", source=str(src), destination=str(tmp_path / "folder"))
    assert (tmp_path / "folder" / "s.txt").exists()
    call(app, "quanta.files.move", source=str(tmp_path / "c.txt"), destination=str(tmp_path / "m.txt"))
    assert not (tmp_path / "c.txt").exists() and (tmp_path / "m.txt").exists()
    with pytest.raises(NodeError, match="same"):
        call(app, "quanta.files.move", source=str(src), destination=str(src), overwrite=True)
    with pytest.raises(NodeError, match="not empty"):
        call(app, "quanta.files.delete", path=str(tmp_path / "folder"))
    assert call(app, "quanta.files.delete", path=str(tmp_path / "folder"), recursive=True)["deleted"]
    assert not (tmp_path / "folder").exists()
    assert call(app, "quanta.files.delete", path=str(tmp_path / "gone"), missing_ok=True)["deleted"] is False
    with pytest.raises(NodeError, match="root"):
        call(app, "quanta.files.delete", path=os.path.abspath(os.sep), recursive=True)


def test_destructive_nodes_need_deliberate_execution(app, tmp_path):
    f = tmp_path / "keep.txt"
    f.write_text("k")
    w = wf([("d", "quanta.files.delete", {"path": str(f)})], [])
    res = app.run_sync(w, retain_all=True)
    assert res.nodes["d"].executions == 0 and f.exists()
    w = wf([("d", "quanta.files.delete", {"path": str(f)}, {"timing": {"auto": "once"}})], [])
    res = app.run_sync(w, retain_all=True)
    assert res.nodes["d"].executions == 1 and not f.exists()


def test_path_join_split(app):
    assert call(app, "quanta.files.path_join", {"a": "x", "b": "y.txt"}, separator="forward")["path"] == "x/y.txt"
    assert call(app, "quanta.files.path_join", {"parts": ["a", "b", "c"]}, separator="forward")["path"] == "a/b/c"
    s = call(app, "quanta.files.path_split", {"path": "dir/sub/name.tar.gz"})
    assert s["name"] == "name.tar.gz" and s["stem"] == "name.tar" and s["suffix"] == ".gz"
    assert s["parts"] == ["dir", "sub", "name.tar.gz"]


def test_file_watch_poll(app, tmp_path):
    w = wf([("fw", "quanta.files.watch", {"path": str(tmp_path), "interval": 0.05, "backend": "poll",
                                         "pattern": "*.txt"}),
            ("buf", "quanta.state.rolling_buffer", {"capacity": 20})],
           [("fw.change", "buf.value")])
    assert app.validate(w).ok

    async def scenario():
        r = app.prepare(w, retain_all=True)
        task = asyncio.create_task(r.execute())
        await asyncio.sleep(0.4)
        f = tmp_path / "n.txt"
        f.write_text("1")
        (tmp_path / "ignored.log").write_text("1")
        await asyncio.sleep(0.3)
        f.write_text("22")
        await asyncio.sleep(0.3)
        f.unlink()
        await asyncio.sleep(0.3)
        r.cancel()
        res = await asyncio.wait_for(task, 10)
        await r.close()
        return res

    res = asyncio.run(scenario())
    assert res.mode == "realtime"
    got = list(res.output("buf", "window"))
    # write_text truncates then writes: under load a poll can see both steps as two changes
    assert [e for i, e in enumerate(got) if i == 0 or got[i - 1] != e] == ["created", "modified", "deleted"]


def test_delete_refuses_home_cwd_and_their_parents(app, tmp_path, monkeypatch):
    from nodekit import call
    from quanta.sdk import NodeError
    monkeypatch.chdir(tmp_path)
    for target in ("~", ".", str(tmp_path.parent)):
        with pytest.raises(NodeError, match="refusing"):
            call(app, "quanta.files.delete", path=target, recursive=True)
    assert tmp_path.exists()


def test_move_overwrite_restores_destination_on_failure(app, tmp_path, monkeypatch):
    import shutil as sh
    from nodekit import call
    from quanta.sdk import NodeError
    src, dst = tmp_path / "a.txt", tmp_path / "b.txt"
    src.write_text("new")
    dst.write_text("old")

    def boom(*a, **k):
        raise OSError(13, "Permission denied")
    monkeypatch.setattr(sh, "move", boom)
    with pytest.raises(NodeError, match="Permission denied"):
        call(app, "quanta.files.move", {"source": str(src), "destination": str(dst)}, overwrite=True)
    assert dst.read_text() == "old" and src.read_text() == "new"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["a.txt", "b.txt"]


def test_copy_folder_overwrite_replaces_it(app, tmp_path):
    from nodekit import call
    (tmp_path / "s").mkdir()
    (tmp_path / "s" / "one").write_text("1")
    (tmp_path / "d" / "s").mkdir(parents=True)
    (tmp_path / "d" / "s" / "stale").write_text("x")
    call(app, "quanta.files.copy", {"source": str(tmp_path / "s"), "destination": str(tmp_path / "d")},
         overwrite=True)  # into d: d/s is replaced, not merged
    assert sorted(p.name for p in (tmp_path / "d" / "s").iterdir()) == ["one"]
    assert sorted(p.name for p in (tmp_path / "d").iterdir()) == ["s"]
