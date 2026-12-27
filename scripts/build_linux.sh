#!/usr/bin/env bash
# Build against glibc 2.28 to support hosts older than the Actions runner.
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"
mkdir -p dist
image=quay.io/pypa/manylinux_2_28_x86_64@sha256:277f0f39fe27975b3e40beaab66f459089f574bd0429b84baa319052a9fada8a
git archive HEAD | docker run -i --rm --platform linux/amd64 \
    -v "$PWD/dist:/artifacts" "$image" bash -euo pipefail -c '
    export PATH=/opt/python/cp312-cp312/bin:$PATH
    mkdir -p /tmp/source
    cd /tmp/source
    tar xf -
    # PyInstaller needs libpython.so. Use a shared CPython build with
    # manylinux 2.28 as the system library and package compatibility baseline.
    python -m venv /tmp/bootstrap
    /tmp/bootstrap/bin/python -m pip install uv==0.14.0
    /tmp/bootstrap/bin/uv venv --managed-python --python 3.12 /tmp/venv
    /tmp/bootstrap/bin/uv pip install --python /tmp/venv/bin/python ".[build]" pexpect
    export PATH=/tmp/venv/bin:$PATH
    version=$(python scripts/check_version.py)
    pyinstaller deep_coder.spec
    dist/deep-coder --version | grep -F "deep-coder $version"
    PATH="$PWD/dist:$PATH" python scripts/smoke_cli.py
    tar -C dist -czf "/artifacts/deep-coder-$version-linux-x86_64.tar.gz" deep-coder
'
