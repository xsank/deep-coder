"""Local benchmark ledger. Only the parent writes batches and issues trial leases."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import tempfile
from contextlib import contextmanager
from pathlib import Path


def fingerprint(data) -> str:
    return hashlib.sha256(json.dumps(data, sort_keys=True, allow_nan=False).encode()).hexdigest()


def implementation() -> str:
    import deep_coder

    root = Path(deep_coder.__file__).parent
    sources = {
        str(path.relative_to(root)): hashlib.sha256(path.read_bytes()).hexdigest()
        for pattern in ("*.py", "*.txt")
        for path in root.rglob(pattern)
    }
    for path in Path(__file__).parent.glob("*.py"):
        sources["benchmarks/" + path.name] = hashlib.sha256(path.read_bytes()).hexdigest()
    return fingerprint(sources)


def atomic(path: Path, data: bytes):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        try:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
            f.close()
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)


def save(path, obj):
    atomic(path, json.dumps(obj, ensure_ascii=False, indent=2, allow_nan=False).encode())


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def run_directory(root, name):
    if not re.fullmatch("[a-zA-Z0-9][a-zA-Z0-9_-]{0,79}", name):
        raise ValueError("无效评测批次 ID")
    path = root / "runs" / name
    if path.is_symlink():
        raise ValueError("批次目录不能为符号链接")
    return path


@contextmanager
def locked(folder):
    """OS releases locks on crashes. A stale lock file alone never blocks resume."""
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (folder / ".lock").open("a+b") as stream:
        try:
            if os.name == "nt":
                import msvcrt

                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise ValueError("批次正在运行，请勿并发恢复") from exc
        yield


class Ledger:
    def __init__(self, folder, config, total_budget, *, state=None):
        self.folder = folder
        self.path = folder / "state.json"
        if state is not None:
            self.state = state
            if config != self.state["config"]:
                raise ValueError("代码、模型、题目或评测参数变化，请创建新批次")
            if total_budget is not None:
                self.state["limit"] = total_budget
        else:
            if self.path.exists():
                raise ValueError("批次 ID 已存在，请使用 --resume 或更换 ID")
            self.state = dict(
                config=config,
                limit=total_budget,
                uncertain=0.0,
                reserved={},
                rows={},
                pending_grade={},
            )
        self.rows = self.state["rows"]
        self.reserved = self.state["reserved"]
        self.pending = self.state["pending_grade"]
        self.limit = self.state["limit"]
        # A crash may occur after a paid request but before receiving usage.
        # Keep the entire abandoned lease charged against the batch ceiling.
        self.state["uncertain"] += sum(self.reserved.values())
        self.reserved.clear()

    @property
    def spent(self):
        return math.fsum(
            r["cost_cny"] or 0
            for r in [*self.rows.values(), *self.pending.values()]
            if not r.get("cached")
        )

    @property
    def committed(self):
        return self.spent + self.state["uncertain"] + sum(self.reserved.values())

    def flush(self):
        save(self.path, self.state)

    def can_reserve(self, amount):
        return self.limit is None or self.committed + amount <= self.limit + 1e-12

    def reserve(self, key, amount):
        if key in self.rows or key in self.reserved or key in self.pending:
            raise ValueError("重复任务")
        if not self.can_reserve(amount):
            return False
        self.reserved[key] = amount
        self.flush()
        return True

    def save_patch(self, key, row, patch):
        if patch is not None:
            data = patch.encode()
            atomic(self.folder / f"{key}.patch", data)
            row["patch_sha256"] = hashlib.sha256(data).hexdigest()
        else:
            row["patch_sha256"] = None

    def stage(self, key, row, patch):
        self.save_patch(key, row, patch)
        amount = self.reserved.pop(key, 0.0)
        if row.get("error") and row["error"] != "budget":
            # Interrupted streams can have a real bill but no final usage event.
            self.state["uncertain"] += max(0.0, amount - (row["cost_cny"] or 0))
        self.pending[key] = row
        self.flush()

    def finish(self, key, row):
        self.pending.pop(key)
        self.rows[key] = row
        self.flush()


def read_patch(folder, key, row):
    if not row["patch_sha256"]:
        return None
    data = (folder / f"{key}.patch").read_bytes()
    if hashlib.sha256(data).hexdigest() != row["patch_sha256"]:
        raise ValueError(f"{key} 补丁校验失败")
    return data.decode()


def cached(path, identity):
    if not path.exists():
        return None
    entry = load(path)
    if entry["identity"] != identity or fingerprint(entry["result"]) != entry["checksum"]:
        raise ValueError("缓存数据损坏")
    return entry["result"]


def cache_result(path, identity, row, patch):
    result = dict(row=row, patch=patch)
    save(path, dict(identity=identity, checksum=fingerprint(result), result=result))
