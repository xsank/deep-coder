"""Capture fixture-only patches. Replay on clean inputs, never run candidates on the host."""

from __future__ import annotations

import ast
import difflib
import os
import subprocess
import tempfile
from pathlib import Path

if __package__:
    from . import regressions
else:
    import regressions


def _read(root, files):
    if {p.name for p in root.iterdir()} != set(files):
        return None
    result = {}
    for name in files:
        p = root / name
        if p.is_symlink() or not p.is_file() or p.stat().st_size > 262144:
            return None
        try:
            result[name] = p.read_bytes().decode("utf-8")
        except UnicodeError:
            return None
    return result


def capture(root, files):
    candidate = _read(root, files)
    if candidate is None:
        return None
    chunks = []
    for name, (original, _) in files.items():
        for line in difflib.unified_diff(
            (original + "\n").splitlines(True),
            candidate[name].splitlines(True),
            f"a/{name}",
            f"b/{name}",
        ):
            chunks.append(line)
            if not line.endswith("\n"):
                chunks.append("\n\\ No newline at end of file\n")
    return "".join(chunks)


def restore(files, patch):
    """Only fixture paths may be touched. Never apply a patch in a user's tree."""
    if patch is None:
        return None
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        for name, (original, _) in files.items():
            (root / name).write_bytes((original + "\n").encode())
        if patch:
            env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
            env.update(
                GIT_CONFIG_GLOBAL=os.devnull,
                GIT_CONFIG_NOSYSTEM="1",
                GIT_CEILING_DIRECTORIES=str(root.parent),
            )
            result = subprocess.run(
                [
                    "git",
                    "apply",
                    "--no-index",
                    "--whitespace=nowarn",
                    *(f"--include={name}" for name in files),
                    "-",
                ],
                cwd=root,
                env=env,
                input=patch.encode(),
                capture_output=True,
                timeout=15,
            )
            if result.returncode or capture(root, files) != patch:
                raise ValueError("补丁无法在初始代码上完整重放")
        return _read(root, files)


def grade(case, files, patch, *, real, docker):
    candidate = restore(files, patch)
    if candidate is None:
        return False
    if real:
        return regressions.verify(case, candidate, docker=docker)
    try:
        return all(
            ast.dump(ast.parse(candidate[k])) == ast.dump(ast.parse(goal))
            for k, (_, goal) in files.items()
        )
    except (SyntaxError, ValueError, RecursionError):
        return False
