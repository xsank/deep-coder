"""Behavioral regressions and feature tasks from Deep Coder v0.1.0.

Fixtures are verbatim modules from commit 125f17acbe1fcb345e435d00c28166c1dac22182.
Only the initial module(s) and issue description are visible to an agent.
"""

from __future__ import annotations

import os
import subprocess
import sys
import uuid
from pathlib import Path

FIXTURES = Path(__file__).parent / "fixtures"
IMAGE = "python:3.11-slim"
CASES = {}
TESTS = {}


def case(key, issue, test, **patches):
    files = {}
    for module, edits in patches.items():
        name = module + ".py"
        source = (FIXTURES / (name + ".txt")).read_text(encoding="utf-8").rstrip("\n")
        reference = source
        for before, after in edits:
            if before not in reference:
                raise ValueError(f"Stale fixture {name}")
            reference = reference.replace(before, after)
        files[name] = source, reference
    CASES[key] = issue, files
    TESTS[key] = test


PLAN = """
from task import Task, Plan, TaskStatus
a = Task("a", "one")
b = Task("b", "two", depends_on=["a"])
valid = Plan("ok", [b, a])
assert valid.get_ready_tasks() == [a]
a.mark_completed("done")
assert valid.get_ready_tasks() == [b]
def reject(tasks):
    try:
        Plan("invalid", tasks)
    except ValueError:
        return
    raise AssertionError("invalid graph accepted")
"""

case(
    "dag",
    "修复计划调度中非法依赖导致静默停滞的问题。Plan 构造时应拒绝重复 ID、"
    "缺失依赖和任意环，抛 ValueError，并允许乱序合法图。",
    PLAN
    + """
reject([b])
reject([a, Task("a", "duplicate")])
reject([Task("x","x",depends_on=["x"])])
reject([Task("a","one",depends_on=["b"]), b])
reject([Task("x","x",depends_on=["y"]),Task("y","y",depends_on=["z"]),
        Task("z","z",depends_on=["x"])])
""",
    task=[
        (
            "    def get_ready_tasks",
            """    def __post_init__(self):
        from graphlib import TopologicalSorter
        graph = {t.id: t.depends_on for t in self.tasks}
        if len(graph) != len(self.tasks) or any(
                dep not in graph for deps in graph.values() for dep in deps):
            raise ValueError("invalid graph")
        TopologicalSorter(graph).prepare()

    def get_ready_tasks""",
        )
    ],
)

case(
    "plan_schema",
    "强化 Task.from_dict 校验。空白或非字符串 id、description、"
    "非字符串列表形式的工具和依赖，以及非文本 context 均应抛 ValueError。保留默认值。",
    PLAN
    + """
data = {"id":"x","description":"normal","status":"completed"}
assert Task.from_dict(data).status.value=="pending"
for k,v in [("id","  "),("id",0),("description",None),("description",""),
            ("depends_on","ab"),("tools_needed",["a",1]),("context",False)]:
    try:
        Task.from_dict({"id":"x","description":"test",k:v})
    except ValueError:
        continue
    raise AssertionError(k)
""",
    task=[
        (
            "        return cls(\n            id=",
            """        for key in ("id", "description"):
            if not isinstance(data.get(key), str) or not data[key].strip():
                raise ValueError(key)
        for key in ("tools_needed", "depends_on"):
            items = data.get(key, [])
            if not isinstance(items, list) or not all(isinstance(i, str) for i in items):
                raise ValueError(key)
        if not isinstance(data.get("context", ""), str):
            raise ValueError("context")
        return cls(
            id=""",
        )
    ],
)

case(
    "retry",
    "修复 Task 的重试状态。进入重试清空陈旧结果和错误，保留累计重试次数。"
    "完成和失败互相清空对方字段。",
    PLAN
    + """
a.mark_failed("oops")
assert a.result is None and a.error=="oops"
a.mark_retrying()
assert a.error is None and a.result is None and a.retry_count==1
a.mark_completed("ok")
a.mark_retrying()
assert a.result is None and a.retry_count==2
a.mark_failed("x")
a.mark_completed("done")
assert a.error is None and a.result=="done"
""",
    task=[
        ("self.result = result", "self.result = result\n        self.error = None"),
        ("self.error = error", "self.error = error\n        self.result = None"),
        ("self.retry_count += 1", "self.retry_count += 1\n        self.result = None"),
    ],
)

MODELS = """
from models import ModelRegistry, ModelRole
reg = ModelRegistry()
assert reg.resolve(" pro ").role == ModelRole.PRO
assert reg.resolve(" FLASH ").role == ModelRole.FLASH
"""
ALIAS = [
    ('"deepseek-v4-flash",', '"deepseek-flash",'),
    ('"flash", "deepseek-flash",', '"flash", "deepseek-v4-flash",'),
]
FLASH = """
for name in ("deepseek-v4-flash", "deepseek-flash", "deepseek-chat", "flash", "DeepSeek-Reasoner"):
    assert reg.resolve(name).id == "deepseek-flash"
assert reg.get_pro().id == "deepseek-v4-pro"
"""
case(
    "model_alias",
    "更新 Flash 的规范 ID 为 deepseek-flash，所有旧别名和旧 ID 都要继续解析到它，Pro 保持不变。",
    MODELS + FLASH,
    models=ALIAS,
)

case(
    "registry_copy",
    "修复 list_models 返回的可变对象污染全局注册表的问题，要求嵌套 aliases 也隔离。",
    MODELS
    + """
data = reg.list_models()
data[0].aliases.clear()
data[1].id = "corrupt"
data.clear()
assert "pro" in reg.get_pro().aliases
assert reg.get_flash().id == "deepseek-v4-flash"
assert len(reg.list_models()) == 2
""",
    models=[
        ("return list(self._models)", "import copy\n        return copy.deepcopy(self._models)")
    ],
)

MEMORY = """
from memory import Memory, MemoryStore, MemoryType
store = MemoryStore(".")
m = Memory("run", MemoryType.USER, "run", "", "use a virtualenv")
store.save(m)
assert store.get("run").content == m.content
"""
EMPTY = [(r"^(\w+):\s*(.+)$", r"^(\w+):[ \t]*(.*)$")]
EMPTY_TEST = """
loaded = store.get("run")
assert loaded.description == "" and loaded.created == m.created
m.description = "a: b"
store.save(m)
assert store.get("run").description == "a: b"
"""
case(
    "frontmatter",
    "修复 MemoryStore 空 description 吞掉下一行 created 字段，保证带冒号的描述和正文可往返。",
    MEMORY + EMPTY_TEST,
    memory=EMPTY,
)

case(
    "memory_search",
    "修改 MemoryStore.search，去除查询首尾空白，忽略大小写，纯空白返回空列表。",
    MEMORY
    + """
assert [x.id for x in store.search("  VirtUALenv  ")] == ["run"]
assert store.search("  ") == []
assert store.search("none") == []
""",
    memory=[
        ("q = query.lower()", "q = query.strip().lower()\n        if not q:\n            return []")
    ],
)

case(
    "slug",
    "修复 slugify 长标题截断后末尾产生连字符的问题。继续保留中文、64 字符上限及空标题兜底。",
    MEMORY
    + """
for title in ["a"*63+" next","  "+"我"*63+"---b "]:
    assert store.slugify(title) == title.strip()[:63]
assert store.slugify("!!!") == "memory"
assert store.slugify(" My  标题 ") == "my-标题"
assert len(store.slugify("z"*80)) == 64
""",
    memory=[('slug[:64] or "memory"', 'slug[:64].rstrip("-") or "memory"')],
)

SNAP = """
from pathlib import Path
from base import SnapshotTracker
s = SnapshotTracker()
p = Path("sample.txt")
"""
case(
    "undo",
    "修复 SnapshotTracker 连续编辑同一文件只能撤销一次的问题。"
    "每次 capture 分步撤销，累计 diff 始终对照首次基线，支持新文件。",
    SNAP
    + """
for original in (None, "old"):
    if original is not None:
        p.write_text(original)
    s.capture(str(p))
    p.write_text("one")
    s.capture(str(p))
    p.write_text("two")
    assert s.get_diffs() == [(str(p.resolve()),original,"two")]
    s.undo_last()
    assert p.read_text()=="one"
    assert s.get_diffs() == [(str(p.resolve()),original,"one")]
    s.undo_last()
    assert (p.read_text() if p.exists() else None) == original
    assert s.undo_last() is None and not s.has_changes
""",
    base=[
        ("        if key in self._modified_files:\n            return\n", ""),
        ("self._modified_files[key] = content", "self._modified_files.setdefault(key, content)"),
        ("self._modified_files[key] = None", "self._modified_files.setdefault(key, None)"),
        (
            "self._modified_files.pop(snap.file_path, None)",
            "if not any(v.file_path == snap.file_path for v in self._snapshots):\n"
            "            self._modified_files.pop(snap.file_path, None)",
        ),
    ],
)

case(
    "crlf",
    "修复 SnapshotTracker 对 Windows 换行的处理，纯换行改动也要出现在 "
    "get_diffs 和 has_changes，undo_last 必须逐字节恢复。",
    SNAP
    + r"""
p.write_bytes(b"one\r\ntwo\r\n")
s.capture(str(p))
p.write_bytes(b"one\ntwo\n")
assert s.has_changes and s.get_diffs()[0][1:] == ("one\r\ntwo\r\n","one\ntwo\n")
s.undo_last()
assert p.read_bytes()==b"one\r\ntwo\r\n" and not s.has_changes
""",
    base=[
        (
            '.read_text(encoding="utf-8", errors="replace")',
            '.read_bytes().decode("utf-8", errors="replace")',
        ),
        (
            'path.write_text(snap.original_content, encoding="utf-8")',
            'path.write_bytes(snap.original_content.encode("utf-8"))',
        ),
    ],
)

case(
    "tree",
    "修复 _build_directory_tree 跟随文件和目录符号链接、列出 .deep-coder "
    "内部配置的问题。保留普通项目文件。",
    """
from context import _build_directory_tree
from pathlib import Path
p = Path("work")
p.mkdir()
(p/"main.py").touch()
(p/".deep-coder").mkdir()
(p/".deep-coder"/"config.toml").touch()
(p/"loop").symlink_to(p.resolve())
(p/"alias").symlink_to("main.py")
tree = _build_directory_tree("work")
assert "main.py" in tree
assert all(s not in tree for s in ("loop","alias","config.toml",".deep-coder"))
""",
    context=[
        ('        ".git",', '        ".git", ".deep-coder",'),
        ("if e.is_dir()", "if not e.is_symlink() and e.is_dir()"),
        ("if e.is_file()", "if not e.is_symlink() and e.is_file()"),
    ],
)

case(
    "batch",
    "同时修改两个模块。Flash 的规范 ID 更新为 deepseek-flash 并兼容旧别名和旧 ID，"
    "修复 MemoryStore 空描述吞掉 created 字段的问题。",
    MODELS + FLASH + MEMORY + EMPTY_TEST,
    models=ALIAS,
    memory=EMPTY,
)


def verify(key: str, files: dict[str, str], *, docker: bool) -> bool:
    """Run only frozen sources locally. Every generated candidate requires Docker."""
    baseline = CASES[key][1]
    if files.keys() != baseline.keys():
        return False
    if not docker and not all(files[k].rstrip("\n") in baseline[k] for k in files):
        raise ValueError("模型生成代码只能在容器中执行")
    program = (
        "import sys, os, tempfile, pathlib\n"
        "os.chdir(tempfile.mkdtemp())\n"
        "os.environ['HOME']=os.getcwd()\n"
        f"for k,v in {files!r}.items(): pathlib.Path(k).write_text(v, encoding='utf8')\n"
        "sys.path.insert(0, os.getcwd())\n" + TESTS[key] + "\nsys.exit(42)\n"
    )
    name = "deep-coder-test-" + uuid.uuid4().hex
    command = [sys.executable, "-I", "-B", "-"]
    if docker:
        command = [
            "docker",
            "run",
            "--rm",
            "--pull=never",
            "--name",
            name,
            "-i",
            "--network=none",
            "--read-only",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges",
            "--user=65534:65534",
            "--memory=192m",
            "--pids-limit=32",
            "--cpus=1",
            "--tmpfs=/tmp:rw,noexec,nosuid,size=16m",
            IMAGE,
            "python",
            "-I",
            "-B",
            "-",
        ]
    try:
        result = subprocess.run(
            command,
            input=program.encode(),
            timeout=20,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=None if docker else {"PATH": os.defpath},
        )
    except subprocess.TimeoutExpired:
        if docker:
            subprocess.run(["docker", "rm", "-f", name], capture_output=True, timeout=10)
        return False
    if docker and result.returncode in (125, 126, 127):
        raise RuntimeError(f"无法启动隔离评测，请检查 Docker 和本地镜像 {IMAGE}")
    return result.returncode == 42
