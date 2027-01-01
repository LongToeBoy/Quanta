"""Hugging Face Hub access behind a small client interface (so tests and other hubs can stand in).

Policy: a dataset is never downloaded implicitly. ``HubClient.info`` reads repository metadata,
``HubClient.filesystem`` gives a pyarrow filesystem that fetches byte ranges on demand (Parquet
footers and selected row groups/columns), and ``download`` fetches one named file into the cache only
when the caller asked for download mode. The revision is resolved to a commit SHA once, and every later
access uses that SHA, so one run reads one consistent snapshot."""
from __future__ import annotations

import re
from dataclasses import dataclass, field

import pyarrow.fs as pafs

from quanta.sdk import NodeError

SHA = re.compile(r"^[0-9a-f]{40}$")


@dataclass
class HubInfo:
    repo: str
    sha: str
    private: bool = False
    gated: str | bool = False
    files: list[tuple[str, int | None]] = field(default_factory=list)
    card: dict = field(default_factory=dict)
    license: str | None = None


class HubClient:
    def info(self, repo: str, revision: str, token: str | None) -> HubInfo:
        raise NotImplementedError

    def filesystem(self, repo: str, sha: str, token: str | None) -> tuple[pafs.FileSystem, str]:
        """(filesystem, path prefix): the file ``a/b.parquet`` is ``prefix + 'a/b.parquet'``."""
        raise NotImplementedError

    def download(self, repo: str, sha: str, path: str, cache_dir: str | None, token: str | None) -> str:
        raise NotImplementedError


class HuggingFaceClient(HubClient):
    """The real Hub, through ``huggingface_hub`` (installed with this extension's dependencies)."""

    @staticmethod
    def _hf():
        try:
            import huggingface_hub as hf
        except ImportError:
            raise NodeError("huggingface_hub is not installed: pip install huggingface_hub") from None
        return hf

    def _fail(self, e: Exception, repo: str, revision: str | None = None):
        hf = self._hf()
        name = type(e).__name__
        if isinstance(e, hf.errors.GatedRepoError):
            return NodeError(f"'{repo}' is gated: accept its terms on the dataset page and provide an access token "
                             "(token parameter; use a secret) from an account that has access")
        if isinstance(e, hf.errors.RepositoryNotFoundError):
            return NodeError(f"dataset '{repo}' was not found or is private; with no token the Hub reports both the same way "
                             "(check the id, or provide a token that can read it)")
        if isinstance(e, hf.errors.RevisionNotFoundError):
            return NodeError(f"revision '{revision}' does not exist in '{repo}'")
        if isinstance(e, (hf.errors.HfHubHTTPError, OSError)):
            return NodeError(f"Hugging Face request failed ({name}): {str(e)[:300]}")
        return None

    def info(self, repo, revision, token):
        hf = self._hf()
        try:
            d = hf.HfApi().dataset_info(repo, revision=revision or None, files_metadata=True, token=token or False)
        except Exception as e:  # noqa: BLE001
            raise self._fail(e, repo, revision) or e from None
        card = d.card_data.to_dict() if getattr(d, "card_data", None) is not None else {}
        files = [(s.rfilename, getattr(s, "size", None)) for s in (d.siblings or [])]
        return HubInfo(repo, d.sha, bool(d.private), d.gated, files, card, card.get("license") if isinstance(card, dict) else None)

    def filesystem(self, repo, sha, token):
        hf = self._hf()
        fs = hf.HfFileSystem(token=token or False)
        return pafs.PyFileSystem(pafs.FSSpecHandler(fs)), f"datasets/{repo}@{sha}/"

    def download(self, repo, sha, path, cache_dir, token):
        hf = self._hf()
        try:
            return hf.hf_hub_download(repo, path, repo_type="dataset", revision=sha, cache_dir=cache_dir or None, token=token or False)
        except Exception as e:  # noqa: BLE001
            raise self._fail(e, repo, sha) or e from None


_factory = HuggingFaceClient


def client() -> HubClient:
    return _factory()


def set_client_factory(factory) -> None:
    """Tests (or another hub) replace the client; ``None`` restores the real Hugging Face client."""
    global _factory
    _factory = factory or HuggingFaceClient


def parquet_files(files: list[tuple[str, int | None]]) -> list[tuple[str, int | None]]:
    return sorted((p, s) for p, s in files if p.lower().endswith(".parquet"))


def _tokens(stem: str) -> list[str]:
    return [t for t in re.split(r"[-_.]", stem.lower()) if t]


def detect_layout(files: list[tuple[str, int | None]]) -> dict:
    """Configs and splits visible in the Parquet file names: ``{'configs': [...], 'splits': [...]}``.
    Layouts understood: ``data/train-0000.parquet``, ``train/0000.parquet``, ``config/train-0000.parquet``,
    ``config/train/0000.parquet``. Anything else shows up as file paths only; the parameters then select by
    ``path_glob``."""
    configs, splits = set(), set()
    for path, _ in parquet_files(files):
        parts = path.split("/")
        stem = parts[-1].rsplit(".", 1)[0]
        split = _tokens(stem)[0] if parts[-1][0].isalpha() and len(parts) >= 1 and re.match(r"^[A-Za-z]+[-_.]?\d*", stem) else None
        if len(parts) == 1:
            if split:
                splits.add(split)
        elif len(parts) == 2:
            if parts[0] in ("data", "train", "test", "validation", "val", "dev"):
                if parts[0] != "data":
                    splits.add(parts[0])
                elif split:
                    splits.add(split)
            else:
                configs.add(parts[0])
                if split:
                    splits.add(split)
        else:
            configs.add(parts[0] if parts[0] != "data" else parts[1])
            splits.add(parts[-2] if parts[-2] not in ("data", parts[0]) else (split or parts[-1]))
    return {"configs": sorted(configs), "splits": sorted(splits)}


def select_files(files: list[tuple[str, int | None]], config: str, split: str, glob: str = "") -> list[tuple[str, int | None]]:
    """Parquet files of one config and split; explicit errors when nothing or too much matches."""
    import fnmatch
    pq = parquet_files(files)
    if not pq:
        raise NodeError("the dataset has no Parquet files at this revision; it is stored in another format. Either pick a revision "
                        "that has Parquet (for example the Hub's auto-converted branch 'refs/convert/parquet') or download and "
                        "convert it yourself; this node never converts silently")
    sel = pq
    if glob:
        sel = [f for f in sel if fnmatch.fnmatch(f[0], glob)]
    if config:
        sel = [f for f in sel if f[0].split("/")[0] == config or f[0].split("/")[-1].startswith(config + "-")
               or ("/" + config + "/") in ("/" + f[0])]
    if split:
        def has_split(path: str) -> bool:
            parts = path.split("/")
            return split in parts[:-1] or any(t == split for t in _tokens(parts[-1].rsplit(".", 1)[0])[:1])
        sel = [f for f in sel if has_split(f[0])]
    if not sel:
        layout = detect_layout(files)
        raise NodeError(f"no Parquet files match config='{config}' split='{split}' path_glob='{glob}'. Configs seen: "
                        f"{layout['configs'] or '(none)'}; splits seen: {layout['splits']}; first files: {[f[0] for f in pq[:8]]}")
    if not config and not glob:
        tops = {f[0].split("/")[0] for f in sel if "/" in f[0] and f[0].split("/")[0] != "data"}
        cfgs = {t for t in tops if t not in (split,)}
        if len(cfgs) > 1:
            raise NodeError(f"several configs match ({sorted(cfgs)}); set config to one of them")
    return sel
