"""Small path-blind editing tasks. Execute candidates exclusively inside Docker."""

from __future__ import annotations

import io
import subprocess
import tarfile
import uuid

IMAGES = {
    "go": "golang:1.22",
    "java": "maven:3.9.9-eclipse-temurin-21",
    "typescript": "node:22-bookworm-slim",
}


def unchanged(text):
    return text, text


# Interleave distractors and targets. Only the issue and the original workspace
# are visible to a live agent. No reference implementation or test goes on disk.
CASES = {
    "go": (
        "修复 ClampLimit 分页边界。非正数使用默认值 20，超过 100 返回 100，其余原样返回。"
        "只修改必要源码，保留其他功能。",
        {
            "offset.go": unchanged(
                "package main\n\nfunc ClampOffset(n int) int { return max(n, 0) }"
            ),
            "bounds.go": (
                "package main\n\nfunc ClampLimit(n int) int {\n    return n\n}",
                "package main\n\nfunc ClampLimit(n int) int {\n"
                "    if n <= 0 { return 20 }\n    if n > 100 { return 100 }\n    return n\n}",
            ),
            "page.go": unchanged(
                "package main\n\nfunc PageSize(n int) int { return ClampLimit(n) }"
            ),
        },
    ),
    "java": (
        "修复 Quota.remaining。容量和已用量是非负整数。超额时返回 0，"
        "否则返回剩余额度，保留其他类现有行为。",
        {
            "Balance.java": unchanged("class Balance {\n    int remaining() { return 7; }\n}"),
            "Quota.java": (
                "class Quota {\n    static int remaining(int capacity, int used) {\n"
                "        return capacity - used;\n    }\n}",
                "class Quota {\n    static int remaining(int capacity, int used) {\n"
                "        return Math.max(0, capacity - used);\n    }\n}",
            ),
            "Counter.java": unchanged("class Counter {\n    int used(int n) { return n + 1; }\n}"),
        },
    ),
    "typescript": (
        "将导出函数 parseKey 重命名为 normalizeKey，移除旧导出，"
        "去掉输入两端空白并转成小写。同步更新导入和调用方，保持其他功能不变。",
        {
            "display.ts": unchanged("export function displayKey(s: string) { return s; }"),
            "keys.ts": (
                "export function parseKey(s: string): string { return s; }",
                "export function normalizeKey(s: string): string { "
                "return s.trim().toLowerCase(); }",
            ),
            "route.ts": (
                "import { parseKey } from './keys.ts';\n"
                "export function route(s: string) { return '/' + parseKey(s); }",
                "import { normalizeKey } from './keys.ts';\n"
                "export function route(s: string) { return '/' + normalizeKey(s); }",
            ),
        },
    ),
}

# Exit 42 is required. Compilation failure and early exit(0) cannot report success.
CHECKS = {
    "go": (
        "check.go",
        """package main
import "os"
func main() {
    for i := -50; i < 200; i++ {
        want := min(i, 100)
        if i <= 0 { want = 20 }
        if ClampLimit(i) != want || PageSize(i) != want { panic("pagination") }
    }
    os.Exit(42)
}""",
        "export GOCACHE=/tmp/cache GOPROXY=off GOMAXPROCS=2 CGO_ENABLED=0; "
        "go build -o /tmp/check *.go; exec /tmp/check",
    ),
    "java": (
        "Check.java",
        """class Check {
    public static void main(String[] args) {
        for (int capacity : new int[]{0,1,20,Integer.MAX_VALUE})
            for (int used : new int[]{0,1,3,20,Integer.MAX_VALUE})
                if (Quota.remaining(capacity, used) != Math.max(0,capacity-used))
                    throw new AssertionError();
        System.exit(42);
    }
}""",
        "export JAVA_TOOL_OPTIONS='-Xmx128m -XX:ActiveProcessorCount=1 -XX:+UseSerialGC'; "
        "javac -proc:none *.java; exec java Check",
    ),
    "typescript": (
        "check.mts",
        """import * as api from './keys.ts';
import {route} from './route.ts';
import assert from 'node:assert/strict';
assert.ok(!('parseKey' in api));
for (const s of ['  Foo Bar ', '', ' Mixed-CASE', '123', '中文 A ']) {
    const key = s.trim().toLowerCase();
    assert.equal(api.normalizeKey(s), key);
    assert.equal(route(s), '/' + key);
}
process.exit(42);""",
        "exec node --experimental-strip-types check.mts",
    ),
}


def verify(case, candidate, *, docker):
    files = CASES[case][1]
    if candidate is None or files.keys() != candidate.keys():
        return False
    for name, (old, new) in files.items():
        if old == new and candidate[name].removesuffix("\n") != old:
            return False
    if not docker:
        # No host compiler, subprocess or eval. Compare frozen replay text only.
        return all(candidate[n].removesuffix("\n") == goal for n, (_, goal) in files.items())

    check, program, script = CHECKS[case]
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as archive:
        for name, src in {**candidate, check: program}.items():
            data = src.encode()
            info = tarfile.TarInfo(name)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    container = "deep-coder-locate-" + uuid.uuid4().hex
    tmpfs = "/tmp:rw,nosuid,nodev,size=192m" + (",exec" if case == "go" else ",noexec")
    command = [
        "docker",
        "run",
        "--rm",
        "--pull=never",
        "--name",
        container,
        "-i",
        "--network=none",
        "--read-only",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--user=65534:65534",
        "--memory=512m",
        "--pids-limit=64",
        "--cpus=1",
        "--tmpfs=" + tmpfs,
        "--entrypoint=/bin/sh",
        IMAGES[case],
        "-ec",
        "cd /tmp; export HOME=/tmp; tar -xf -; " + script,
    ]
    try:
        result = subprocess.run(
            command,
            input=buf.getvalue(),
            timeout=50,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except subprocess.TimeoutExpired:
        subprocess.run(["docker", "rm", "-f", container], capture_output=True, timeout=10)
        return False
    if result.returncode in (125, 126, 127):
        raise RuntimeError(f"无法运行隔离判分，请检查 {IMAGES[case]}")
    return result.returncode == 42
