"""Policy for paths used by native tools. Shell commands still require host trust."""

from pathlib import Path


def file_version(path: Path) -> str:
    """Detect replacements and in-place edits without reading the user's content."""
    try:
        st = path.stat()
    except FileNotFoundError:
        return "absent"
    return f"{st.st_dev}:{st.st_ino}:{st.st_size}:{st.st_mtime_ns}:{st.st_ctime_ns}:{st.st_mode}"


PRIVATE = {
    ".git",
    ".deep-coder",
    ".ssh",
    ".aws",
    ".gnupg",
    ".npmrc",
    ".netrc",
    "id_rsa",
    "id_ed25519",
    ".venv",
    "node_modules",
    "__pycache__",
}


def private(path: Path) -> bool:
    return any(
        p.lower() in PRIVATE
        or p.lower().startswith(".env")
        or p.lower().endswith((".key", ".pem", ".p12"))
        for p in path.parts
    )


def workspace_path(root: Path, value: str) -> Path:
    candidate = root / Path(value).expanduser()
    resolved = candidate.resolve()
    if not resolved.is_relative_to(root) or private(resolved.relative_to(root)):
        raise ValueError("路径在工作区外或属于受保护文件")
    if candidate.is_symlink() or (resolved.is_file() and resolved.stat().st_nlink > 1):
        raise ValueError("请使用工作区中的普通文件")
    return resolved


def visible(base: Path, item: Path) -> bool:
    try:
        return (
            not private(item.relative_to(base))
            and not item.is_symlink()
            and (
                item.resolve().is_relative_to(base)
                and (not item.is_file() or item.stat().st_nlink == 1)
            )
        )
    except (OSError, ValueError, RuntimeError):
        return False
