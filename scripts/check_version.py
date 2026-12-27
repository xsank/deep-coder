"""Check release metadata and optionally export the current GitHub release notes."""

import argparse
import json
import re
import sys
from pathlib import Path

if sys.version_info >= (3, 11):
    import tomllib
else:
    import tomli as tomllib

ROOT = Path(__file__).resolve().parents[1]
EXT = ROOT / "plugins" / "vscode"


def read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def latest_entry(path: Path) -> tuple[str, str]:
    entries = re.split(r"^## +", read(path), maxsplit=2, flags=re.MULTILINE)
    if len(entries) < 2:
        raise SystemExit(f"Missing release entry in {path}")
    heading, _, body = entries[1].partition("\n")
    if not body.strip():
        raise SystemExit(f"Empty release notes in {path}")
    return heading.strip(), body.strip()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tag", nargs="?")
    parser.add_argument("--notes", type=Path, help="Write the current changelog entry")
    args = parser.parse_args()

    project = tomllib.loads(read(ROOT / "pyproject.toml"))["project"]
    lock = json.loads(read(EXT / "package-lock.json"))
    version, notes = latest_entry(ROOT / "CHANGELOG.md")
    plugin_version, _ = latest_entry(EXT / "CHANGELOG.md")
    versions = {
        "pyproject": project["version"],
        "python": re.search(r'__version__ = "([^"]+)"', read(ROOT / "deep_coder/__init__.py"))[1],
        "extension": json.loads(read(EXT / "package.json"))["version"],
        "lock": lock["version"],
        "locked root": lock["packages"][""]["version"],
        "changelog": version,
        "extension changelog": plugin_version,
    }
    if args.tag:
        versions["tag"] = args.tag.removeprefix("v")
    if len(set(versions.values())) != 1:
        raise SystemExit(f"Inconsistent release versions: {versions}")

    release = f"https://github.com/xsank/deep-coder/releases/download/v{version}"
    package = project["name"].replace("-", "_")
    install = f"{release}/{package}-{version}-py3-none-any.whl"
    vsix = f"{release}/deep-coder-{version}.vsix"
    if version not in read(ROOT / "README.md"):
        raise SystemExit("Update the README version")
    # Release URLs live in the installation guide. Check local links offline.
    for page in [ROOT / "README.md", *(ROOT / "doc").glob("*.md")]:
        for target in re.findall(r"\]\(([^)\s]+)\)", read(page)):
            if "://" not in target and not (page.parent / target.split("#")[0]).is_file():
                raise SystemExit(f"{page} links to missing {target}")
    documents = {
        "doc/installation.md": read(ROOT / "doc/installation.md"),
        "plugins/vscode/README.md": read(EXT / "README.md"),
        "CHANGELOG.md": notes,
    }
    for name, content in documents.items():
        for expected in (install, vsix):
            if expected not in content:
                raise SystemExit(f"{name} missing {expected}")
    if f"make release V={version}" not in read(ROOT / "CODER.md"):
        raise SystemExit("Update the CODER.md release example")
    if not project["urls"]["Download"].endswith(f"/tag/v{version}"):
        raise SystemExit("Update the GitHub release URL")

    if args.notes:
        args.notes.write_text(notes + "\n", encoding="utf-8")
    print(version)


if __name__ == "__main__":
    main()
