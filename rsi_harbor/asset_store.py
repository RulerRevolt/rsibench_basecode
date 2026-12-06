"""Content-addressed storage for large Harbor workspace and verifier assets."""

from __future__ import annotations

import hashlib
import io
import os
from pathlib import Path
import re
import shutil
import tempfile
from typing import BinaryIO


def _normalize_sha256(value: str) -> str:
    if not isinstance(value, str) or re.fullmatch(r"[a-fA-F0-9]{64}", value) is None:
        raise ValueError("sha256 must contain exactly 64 hexadecimal characters")
    return value.lower()


class AssetStore:
    def __init__(self, root: Path | None = None):
        if root is None:
            root = Path(os.environ.get("RSI_ASSET_STORE_DIR", Path(__file__).resolve().parents[1] / ".assets")) / "sha256"
        self.root = Path(root).resolve()

    def _put(self, source: BinaryIO) -> str:
        self.root.mkdir(parents=True, exist_ok=True)
        digest = hashlib.sha256()
        fd, name = tempfile.mkstemp(dir=self.root, prefix=".asset-")
        temp = Path(name)
        try:
            with os.fdopen(fd, "wb") as output:
                while chunk := source.read(1024 * 1024):
                    digest.update(chunk)
                    output.write(chunk)
                os.fchmod(output.fileno(), 0o444)
            sha = digest.hexdigest()
            dest = self.root / sha[:2] / sha
            dest.parent.mkdir(exist_ok=True)
            if dest.parent.is_symlink():
                raise ValueError(f"Unexpected asset-store symlink: {dest.parent}")
            try:
                os.link(temp, dest)
            except FileExistsError:
                self.get_path(sha)
            return sha
        finally:
            temp.unlink(missing_ok=True)

    def put_bytes(self, data: bytes) -> str:
        return self._put(io.BytesIO(data))

    def put_file(self, src: Path) -> str:
        with Path(src).open("rb") as source:
            return self._put(source)

    def get_path(self, sha256: str) -> Path:
        sha = _normalize_sha256(sha256)
        path = self.root / sha[:2] / sha
        if path.parent.is_symlink() or path.is_symlink() or not path.is_file():
            raise FileNotFoundError(f"Asset not found: {sha}")
        return path

    def stage_asset(self, sha256: str, dest: Path, mode: str = "copy") -> Path:
        if mode not in ("copy", "ro", "symlink"):
            raise ValueError(f"Unknown asset staging mode: {mode!r}")
        source = self.get_path(sha256)
        dest = Path(dest)
        if dest.parent.resolve().is_relative_to(self.root):
            raise ValueError("Asset staging destination must be outside the asset store")
        dest.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=dest.parent, prefix=".stage-") as staging:
            temp = Path(staging) / "asset"
            if mode == "copy":
                shutil.copyfile(source, temp)
                temp.chmod(0o644)
            else:
                try:
                    temp.symlink_to(source)
                except OSError:
                    os.link(source, temp)
            temp.replace(dest)
        return dest
